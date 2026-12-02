"""Black-box checks of the local runner and the shipped example."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples"))
from run_demo import RUNNER, command, git, make_project


RELEASE_GATED_WORKER = (
    "import sys,time\nfrom pathlib import Path\n"
    "started, heartbeat, release, finished, expired = map(Path, sys.argv[1:])\n"
    "heartbeat.write_text(str(time.monotonic()))\n"
    "started.write_text('started')\n"
    "deadline = time.monotonic() + 60\n"
    "while not release.exists():\n"
    " if time.monotonic() >= deadline:\n"
    "  expired.write_text('expired without release')\n  sys.exit(0)\n"
    " heartbeat.write_text(str(time.monotonic()))\n time.sleep(0.02)\n"
    "finished.write_text('released')\n"
)


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="evrik test ")
        self.addCleanup(self.temporary.cleanup)
        self.project = make_project(Path(self.temporary.name) / "project")

    def protocol(self, change):
        path = self.project / ".research/protocol.json"
        value = json.loads(path.read_text(encoding="utf-8"))
        change(value)
        path.write_text(json.dumps(value) + "\n", encoding="utf-8")

    def prepare(self, label="test", *extra):
        return command(self.project, "prepare", "--label", label, *extra)["id"]

    def run_path(self, run_id):
        return self.project / ".research/runs" / run_id

    def invoke(self, action, *args, expected):
        result = subprocess.run(
            [sys.executable, str(RUNNER), action, "--project", str(self.project), *args],
            capture_output=True, text=True, timeout=30, env=os.environ.copy(),
        )
        self.assertEqual(result.returncode, expected, result.stderr or result.stdout)
        payload = json.loads(result.stderr if expected == 2 else result.stdout)
        if expected == 2:
            self.assertIsInstance(payload["error"], str)
        return payload

    def commit_file(self, name, contents):
        (self.project / name).write_text(contents, encoding="utf-8")
        git(self.project, "add", name)
        git(self.project, "commit", "-m", "Change isolated test fixture")

    def inherited_review(self):
        self.commit_file("protected.txt", "Preserve the inherited calibration.\n")
        raw = b"The earlier trial is historical context.\r\n\r\nPreserve the reference calibration in current committed source.\r\n"
        (self.project / ".research/history.md").write_bytes(raw)
        (self.project / ".research/reference.txt").write_bytes((self.project / "protected.txt").read_bytes())
        review = command(self.project, "reconcile", "--note", ".research/history.md")
        units = review["coverage"]
        self.assertEqual("".join(unit["text"] for unit in units).encode("utf-8"), raw)
        self.assertEqual(units[-1]["end_byte"], len(raw))
        return [unit["id"] for unit in units]

    def disposition(self, unit, value, *extra):
        return command(self.project, "reconcile", "--unit", unit, "--disposition", value,
                       "--rationale", "Explicit test classification of the inherited text.", *extra)

    def verify_inherited(self, unit):
        return self.disposition(unit, "verify", "--reference", ".research/reference.txt",
                                "--current", "protected.txt")

    def test_reconciliation_covers_all_text_and_keeps_failed_prerequisites(self):
        context, obligation = self.inherited_review()
        self.disposition(context, "context")
        failure = self.invoke("prepare", "--label", "omitted", expected=2)
        self.assertIn("pending or unresolved", failure["error"])
        self.assertEqual(command(self.project, "inspect")["runs"], [])
        original = (self.project / ".research/reference.txt").read_bytes()
        (self.project / ".research/reference.txt").write_bytes(b"A different recorded calibration.\n")
        failed = self.verify_inherited(obligation)
        self.assertFalse(failed["coverage"][1]["required_comparison"]["equal"])
        self.assertNotEqual(failed["coverage"][1]["required_comparison"]["reference"]["sha256"],
                            failed["coverage"][1]["required_comparison"]["committed"]["sha256"])
        self.disposition(obligation, "context")
        failure = self.invoke("prepare", "--label", "label-is-not-resolution", expected=2)
        self.assertIn("comparison failed", failure["error"])
        (self.project / ".research/reference.txt").write_bytes(original)
        resolved = self.verify_inherited(obligation)
        self.assertTrue(resolved["coverage"][1]["required_comparison"]["equal"])
        self.assertEqual(len(resolved["review"]["events"]), 4)
        self.assertEqual(resolved["review"]["events"][1], failed["review"]["events"][1])
        run_id = self.prepare("resolved")
        self.assertEqual(command(self.project, "run", "--id", run_id)["status"], "completed")

    def test_entry_decision_required_and_no_history_retained(self):
        self.project = make_project(Path(self.temporary.name) / "cold-project", declare_entry=False)
        storage = self.project / ".research"
        protocol = (storage / "protocol.json").read_bytes()
        self.assertEqual(command(self.project, "init")["entry_status"], "required")
        self.assertEqual((storage / "protocol.json").read_bytes(), protocol)
        self.assertEqual(command(self.project, "reconcile")["entry_status"], "required")
        self.assertIn("Entry decision required", self.invoke("prepare", "--label", "missing", expected=2)["error"])
        self.assertFalse((storage / "runs").exists())
        self.assertFalse((storage / "launches.json").exists())
        for options in [("--no-inherited-notes",), ("--no-inherited-notes", "--rationale", " "),
                        ("--no-inherited-notes", "--rationale", "none", "--note", "history.md")]:
            self.invoke("reconcile", *options, expected=2)
        self.assertFalse((storage / "reconciliation").exists())
        rationale = "Fresh synthetic test; no inherited investigation."
        declared = command(self.project, "reconcile", "--no-inherited-notes", "--rationale", rationale)
        self.assertFalse(declared["registered"])
        self.assertFalse(declared["machine_verified"])
        self.assertEqual(declared["entry_status"], "no_inherited_material_declared")
        self.assertEqual(declared["review"]["sources"], [])
        record_path = storage / "reconciliation/review.json"
        original = record_path.read_bytes()
        command(self.project, "reconcile", "--no-inherited-notes", "--rationale", rationale)
        self.invoke("reconcile", "--no-inherited-notes", "--rationale", "Replace the assertion", expected=2)
        self.assertEqual(record_path.read_bytes(), original)
        self.assertEqual(command(self.project, "init")["entry_status"], declared["entry_status"])
        # Even with a recomputed checksum, an empty source list needs a valid declaration.
        invalid = json.loads(original)
        invalid["review"]["no_inherited_material"] = None
        invalid["sha256"] = hashlib.sha256(json.dumps(invalid["review"], sort_keys=True,
                                                      separators=(",", ":")).encode()).hexdigest()
        record_path.write_text(json.dumps(invalid), encoding="utf-8")
        self.invoke("prepare", "--label", "invalid-entry", expected=2)
        self.assertFalse((storage / "runs").exists())
        record_path.write_bytes(original)
        completed = self.prepare("declared")
        self.assertEqual(self.prepare("same-declaration"), completed)
        self.assertEqual(command(self.project, "run", "--id", completed)["status"], "completed")
        unclaimed = self.prepare("before-selected-notes", "--replicate")
        previous_manifest = (self.run_path(unclaimed) / "manifest.json").read_bytes()
        (storage / "history.md").write_text("The earlier result is baseline context.\n", encoding="utf-8")
        selected = command(self.project, "reconcile", "--note", ".research/history.md")
        self.assertEqual(selected["review"]["id"], declared["review"]["id"])
        self.assertEqual(selected["review"]["no_inherited_material"], declared["review"]["no_inherited_material"])
        self.assertIn("pending or unresolved", self.invoke("prepare", "--label", "pending", expected=2)["error"])
        self.assertIn("cannot be cleared", self.invoke("reconcile", "--no-inherited-notes",
                                                      "--rationale", rationale, expected=2)["error"])
        self.disposition(selected["coverage"][0]["id"], "context")
        failure = self.invoke("run", "--id", unclaimed, expected=2)
        self.assertIn("predates selected-note registration", failure["error"])
        self.assertEqual((self.run_path(unclaimed) / "manifest.json").read_bytes(), previous_manifest)
        self.assertEqual(command(self.project, "inspect")["launch_claims_used"], 1)
        fresh = self.prepare("selected-notes")
        self.assertNotEqual(fresh, unclaimed)
        self.assertEqual(command(self.project, "run", "--id", fresh)["status"], "completed")

    def test_registration_preserves_legacy_run_and_reprepare_can_allocate(self):
        self.assertFalse(command(self.project, "reconcile")["registered"])
        baseline = self.prepare("legacy-baseline")
        command(self.project, "run", "--id", baseline)
        self.commit_file("model.json", '{"method":"linear"}\n')
        candidate = self.prepare("legacy-candidate")
        command(self.project, "run", "--id", candidate)
        legacy = self.prepare("legacy-prepared", "--replicate")
        # Isolated legacy-shaped records, not fabricated historical qualification evidence.
        for run_id in (baseline, candidate, legacy):
            path = self.run_path(run_id) / "manifest.json"
            manifest = json.loads(path.read_text(encoding="utf-8"))
            manifest.pop("reconciliation")
            path.write_text(json.dumps(manifest), encoding="utf-8")
        record_path = self.project / ".research/reconciliation/review.json"
        record_path.unlink()
        record_path.parent.rmdir()
        preserved = {path: path.read_bytes() for path in [self.project / ".research/launches.json"] + [
            self.run_path(run_id) / name for run_id in (baseline, candidate, legacy)
            for name in ("manifest.json", "source.zip")]}
        self.assertEqual(command(self.project, "reconcile")["entry_status"], "required")
        self.assertEqual(command(self.project, "inspect")["launch_claims_used"], 2)
        self.assertEqual(command(self.project, "compare", "--baseline", baseline,
                                 "--candidate", candidate)["outcome"], "win")
        self.assertIn("already has a launch claim", self.invoke("run", "--id", baseline, expected=2)["error"])
        self.assertIn("Entry decision required", self.invoke("run", "--id", legacy, expected=2)["error"])
        (self.project / ".research/history.md").write_text("The previous result is only a baseline.\n", encoding="utf-8")
        registered = command(self.project, "reconcile", "--note", ".research/history.md")
        unit = registered["coverage"][0]["id"]
        # An existing schema-1 selected-note record is accepted and updated without migration.
        schema_one = json.loads(record_path.read_text(encoding="utf-8"))
        schema_one["review"]["schema_version"] = 1
        schema_one["review"].pop("no_inherited_material")
        schema_one["sha256"] = hashlib.sha256(json.dumps(schema_one["review"], sort_keys=True,
                                                        separators=(",", ":")).encode()).hexdigest()
        record_path.write_text(json.dumps(schema_one), encoding="utf-8")
        saved_schema_one = record_path.read_bytes()
        self.assertEqual(command(self.project, "reconcile")["review"]["schema_version"], 1)
        self.assertEqual(record_path.read_bytes(), saved_schema_one)
        self.disposition(unit, "context")
        self.assertEqual(command(self.project, "reconcile")["review"]["schema_version"], 1)
        original = (self.run_path(legacy) / "manifest.json").read_bytes()
        failure = self.invoke("run", "--id", legacy, expected=2)
        self.assertIn("prepare a new attributable run", failure["error"])
        fresh = self.prepare("after-registration")
        self.assertNotEqual(fresh, legacy)
        self.assertEqual(self.prepare("same-review"), fresh)
        old = json.loads(original)
        new = command(self.project, "inspect", "--id", fresh)
        self.assertEqual(old["fingerprint"], new["fingerprint"], "Review metadata is not scientific identity")
        self.assertEqual((self.run_path(legacy) / "manifest.json").read_bytes(), original)
        for path, raw in preserved.items():
            self.assertEqual(path.read_bytes(), raw, str(path))
        self.assertEqual(command(self.project, "inspect")["launch_claims_used"], 2)
        self.assertEqual(command(self.project, "run", "--id", fresh)["status"], "completed")
        self.assertEqual(command(self.project, "inspect")["launch_claims_used"], 3)

    def test_reconciliation_is_current_at_launch_but_protects_each_prepared_snapshot(self):
        context, obligation = self.inherited_review()
        self.disposition(context, "context")
        self.verify_inherited(obligation)
        old_id = self.prepare("old-source")
        original_receipt = command(self.project, "inspect", "--id", old_id)["reconciliation"]
        # Unrelated source commits do not require semantic reclassification.
        self.commit_file("model.json", '{"method":"linear"}\n')
        new_id = self.prepare("unrelated-change")
        self.assertEqual(command(self.project, "inspect", "--id", new_id)["reconciliation"], original_receipt)
        # Changed protected bytes require fresh computed evidence before any claim.
        self.commit_file("protected.txt", "An explicitly revised calibration.\n")
        failure = self.invoke("run", "--id", old_id, expected=2)
        self.assertIn("Stale reconciliation", failure["error"])
        self.assertEqual(command(self.project, "inspect")["launch_claims_used"], 0)
        (self.project / ".research/reference.txt").write_bytes((self.project / "protected.txt").read_bytes())
        self.verify_inherited(obligation)
        history = self.project / ".research/history.md"
        history.write_bytes(history.read_bytes() + b"\nAn unresolved external survey can wait while this independent regression runs.\n")
        self.invoke("run", "--id", old_id, expected=2)
        updated = command(self.project, "reconcile", "--note", ".research/history.md")
        self.invoke("run", "--id", old_id, expected=2)
        for unit in updated["coverage"]:
            if unit["disposition"] is None:
                if "Preserve the reference" in unit["text"]:
                    self.verify_inherited(unit["id"])
                else:
                    self.disposition(unit["id"], "independent")
        old = command(self.project, "run", "--id", old_id)
        new = command(self.project, "run", "--id", new_id)
        self.assertEqual(old["reconciliation"], original_receipt)
        self.assertEqual(old["evidence"]["metrics"]["mse"], 21.0)
        self.assertEqual(new["evidence"]["metrics"]["mse"], 0.0)
        self.assertEqual(command(self.project, "compare", "--baseline", old_id, "--candidate", new_id)["outcome"], "win")
        latest = command(self.project, "reconcile")
        self.assertEqual(len(latest["review"]["sources"]), 2)
        self.assertIn("independent", [item["disposition"]["disposition"] for item in latest["coverage"]])

    def test_note_refresh_carries_pending_and_failed_units_until_explicit_revalidation(self):
        context, obligation = self.inherited_review()
        original = (self.project / ".research/reference.txt").read_bytes()
        (self.project / ".research/reference.txt").write_bytes(b"The wrong calibration.\n")
        self.verify_inherited(obligation)
        (self.project / ".research/history.md").write_bytes(b"An updated handoff note.\n")
        updated = command(self.project, "reconcile", "--note", ".research/history.md")
        self.assertEqual({unit["id"] for unit in updated["coverage"] if unit["carried_forward"]}, {context, obligation})
        for unit in updated["coverage"]:
            if not unit["carried_forward"]:
                self.disposition(unit["id"], "context")
        self.assertIn("pending or unresolved", self.invoke("prepare", "--label", "pending-history", expected=2)["error"])
        self.disposition(context, "completed")
        self.disposition(obligation, "independent")
        self.assertIn("comparison failed", self.invoke("prepare", "--label", "failed-history", expected=2)["error"])
        (self.project / ".research/reference.txt").write_bytes(original)
        self.verify_inherited(obligation)
        self.prepare("explicitly-revalidated-history")
        current = command(self.project, "reconcile")
        carried = [unit for unit in current["coverage"] if unit["carried_forward"]]
        self.assertEqual([unit["id"] for unit in carried], [obligation])
        self.assertTrue(carried[0]["required_comparison"]["equal"])
        self.assertEqual(len(current["review"]["sources"]), 2)

    def test_new_protected_selector_requires_a_new_preparation(self):
        context, obligation = self.inherited_review()
        self.disposition(context, "context")
        self.verify_inherited(obligation)
        old_id = self.prepare("before-new-dependency")
        original = (self.run_path(old_id) / "manifest.json").read_bytes()
        (self.project / ".research/new-history.md").write_bytes(b"The committed evaluator must also preserve the inherited version.\n")
        (self.project / ".research/reference.py").write_bytes((self.project / "evaluate.py").read_bytes())
        updated = command(self.project, "reconcile", "--note", ".research/new-history.md")
        new_unit = next(unit["id"] for unit in updated["coverage"] if unit["path"] == ".research/new-history.md")
        self.disposition(new_unit, "verify", "--reference", ".research/reference.py", "--current", "evaluate.py")
        failure = self.invoke("run", "--id", old_id, expected=2)
        self.assertIn("new protected selector", failure["error"])
        self.assertEqual((self.run_path(old_id) / "manifest.json").read_bytes(), original)
        self.assertEqual(command(self.project, "inspect")["launch_claims_used"], 0)
        new_id = self.prepare("after-new-dependency")
        self.assertNotEqual(old_id, new_id)
        self.assertEqual(command(self.project, "run", "--id", new_id)["status"], "completed")

    def test_one_note_preserves_independent_comparisons(self):
        context, obligation = self.inherited_review()
        self.disposition(context, "context")
        reference = self.project / ".research/reference.txt"
        original = reference.read_bytes()
        reference.write_bytes(b"An earlier calibration.\n")
        self.verify_inherited(obligation)
        (self.project / ".research/evaluator.py").write_bytes((self.project / "evaluate.py").read_bytes())
        self.disposition(obligation, "verify", "--reference", ".research/evaluator.py", "--current", "evaluate.py")
        self.assertIn("comparison failed", self.invoke("prepare", "--label", "two-files", expected=2)["error"])
        reference.write_bytes(original)
        current = self.verify_inherited(obligation)
        self.assertEqual({obs["current"]["path"] for obs in current["coverage"][1]["required_comparisons"]},
                         {"protected.txt", "evaluate.py"})
        run_id = self.prepare("both-verified")
        # A second authority for identical current bytes is still a new obligation.
        (self.project / ".research/calibration.txt").write_bytes(original)
        self.disposition(obligation, "verify", "--reference", ".research/calibration.txt", "--current", "protected.txt")
        self.assertIn("new protected selector", self.invoke("run", "--id", run_id, expected=2)["error"])
        self.assertEqual(command(self.project, "inspect")["launch_claims_used"], 0)
        fresh = self.prepare("all-three")
        self.assertEqual(command(self.project, "run", "--id", fresh)["status"], "completed")

    def test_reconciliation_byte_ranges_and_git_reference_read_actual_content(self):
        git(self.project, "config", "core.autocrlf", "true")
        git(self.project, "config", "core.eol", "crlf")
        (self.project / "protected.txt").write_bytes(b"prefix\nretained\nsuffix\n")
        git(self.project, "add", "protected.txt")
        git(self.project, "commit", "-m", "Record LF reference bytes")
        reference_bytes = (self.project / "protected.txt").read_bytes()
        retained = reference_bytes.splitlines(keepends=True)[1]
        start = reference_bytes.index(retained)
        selected_range = f"{start}:{start + len(retained)}"
        reference_commit = git(self.project, "rev-parse", "HEAD")
        (self.project / ".research/history.md").write_text("Only the retained line is protected.\n", encoding="utf-8")
        review = command(self.project, "reconcile", "--note", ".research/history.md")
        unit = review["coverage"][0]["id"]
        (self.project / "protected.txt").write_bytes(b"PREFIX\nretained\nSUFFIX\n")
        git(self.project, "add", "protected.txt")
        git(self.project, "commit", "-m", "Change unprotected LF lines")
        # Neither whole-file identity nor a commit subject can satisfy this relation.
        selectors = ("--reference", "protected.txt", "--reference-revision", reference_commit,
                     "--current", "protected.txt", "--reference-range", selected_range,
                     "--current-range", selected_range)
        result = self.disposition(unit, "verify", *selectors)
        observed = result["coverage"][0]["required_comparison"]
        self.assertNotEqual(observed["reference"]["file_sha256"], observed["current"]["file_sha256"])
        self.assertEqual(observed["reference"]["sha256"], hashlib.sha256(retained).hexdigest())
        self.assertEqual(observed["reference"]["origin"]["commit"], reference_commit)
        self.assertEqual(command(self.project, "run", "--id", self.prepare("partial-content"))["status"], "completed")
        self.assertEqual(git(self.project, "config", "core.autocrlf"), "true")
        self.assertEqual(git(self.project, "config", "core.eol"), "crlf")
        # Explicit archive attributes still cannot weaken exact protected-byte checks.
        self.commit_file(".gitattributes", "protected.txt text eol=crlf\n")
        self.disposition(unit, "verify", *selectors)
        self.assertIn("does not match prepared source", self.invoke(
            "prepare", "--label", "attribute-conversion", expected=2)["error"])
        self.disposition(unit, "verify", "--reference", "protected.txt", "--reference-revision", reference_commit,
                         "--current", "protected.txt")
        self.disposition(unit, "verify", *selectors)
        self.assertIn("comparison failed", self.invoke("prepare", "--label", "whole-file-mismatch", expected=2)["error"])
        self.assertEqual(command(self.project, "inspect")["launch_claims_used"], 1)

    def test_independent_ranges_in_one_file_remain_required(self):
        context, obligation = self.inherited_review()
        self.disposition(context, "context")
        reference = self.project / ".research/reference.txt"
        original = reference.read_bytes()
        reference.write_bytes(b"?" + original[1:])
        for span in ("0:1", "1:3"):
            self.disposition(obligation, "verify", "--reference", ".research/reference.txt", "--current", "protected.txt",
                             "--reference-range", span, "--current-range", span)
        self.assertIn("comparison failed", self.invoke("prepare", "--label", "disjoint-ranges", expected=2)["error"])
        reference.write_bytes(original)
        self.disposition(obligation, "verify", "--reference", ".research/reference.txt", "--current", "protected.txt",
                         "--reference-range", "0:1", "--current-range", "0:1")
        run_id = self.prepare("two-ranges")
        reference.write_bytes(original[:1] + b"?" + original[2:])
        self.assertIn("Stale reconciliation reference", self.invoke("run", "--id", run_id, expected=2)["error"])
        self.assertEqual(command(self.project, "inspect")["launch_claims_used"], 0)

    def test_prepared_code_is_unchanged_by_later_checkout_edits(self):
        baseline = self.prepare("baseline")
        self.commit_file("model.json", '{"method":"linear"}\n')
        candidate = self.prepare("candidate")
        old = command(self.project, "run", "--id", baseline)
        new = command(self.project, "run", "--id", candidate)
        self.assertEqual(old["evidence"]["metrics"]["mse"], 21.0)
        self.assertEqual(new["evidence"]["metrics"]["mse"], 0.0)
        comparison = command(self.project, "compare", "--baseline", baseline, "--candidate", candidate)
        self.assertEqual(comparison["outcome"], "win")
        self.assertEqual(comparison["absolute_improvement"], 21.0)
        for run_id in (baseline, candidate):
            for name in ("manifest.json", "source.zip", "result.json", "run.log"):
                self.assertTrue((self.run_path(run_id) / name).is_file(), name)

    def test_dirty_source_is_rejected_without_allocating_a_run(self):
        (self.project / "model.json").write_text('{"method":"linear"}\n', encoding="utf-8")
        self.invoke("prepare", "--label", "dirty", expected=2)
        self.assertEqual(command(self.project, "inspect")["runs"], [])

    def test_duplicate_json_keys_are_rejected_in_every_evidence_document(self):
        protocol_path = self.project / ".research/protocol.json"
        original_protocol = protocol_path.read_text(encoding="utf-8")
        protocol_path.write_text(original_protocol.rstrip()[:-1] + ',"name":"ambiguous"}', encoding="utf-8")
        self.invoke("prepare", "--label", "duplicate-protocol", expected=2)
        self.assertEqual(command(self.project, "inspect")["runs"], [])
        protocol_path.write_text(original_protocol, encoding="utf-8")
        baseline = self.prepare("valid-json")
        command(self.project, "run", "--id", baseline)
        payload = '{"metrics":{"mse":100,"mse":0}}'
        self.commit_file("evaluate.py", "import sys\nfrom pathlib import Path\nPath(sys.argv[2]).write_text(" + repr(payload) + ", encoding='utf-8')\n")
        candidate = self.prepare("duplicate-result")
        result = self.invoke("run", "--id", candidate, expected=1)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["evidence"]["status"], "invalid")
        self.assertIn("Duplicate JSON", result["evidence"]["reason"])
        self.invoke("compare", "--baseline", baseline, "--candidate", candidate, expected=2)
        for path in (self.project / ".research/launches.json", self.run_path(baseline) / "manifest.json"):
            with self.subTest(document=path.name):
                original = path.read_text(encoding="utf-8")
                path.write_text(original.rstrip()[:-1] + ',"schema_version":1}', encoding="utf-8")
                try:
                    failure = self.invoke("inspect", expected=2)
                    self.assertIn("Duplicate JSON", failure["error"])
                finally:
                    path.write_text(original, encoding="utf-8")

    def test_ledger_reconciliation_rejects_loss_and_preserves_crash_claims(self):
        self.protocol(lambda p: p["budget"].update(max_runs=1))
        first = self.prepare("launched")
        second = self.prepare("unlaunched", "--replicate")
        command(self.project, "run", "--id", first)
        ledger_path = self.project / ".research/launches.json"
        original_ledger = ledger_path.read_text(encoding="utf-8")
        ledger_path.write_text('{"schema_version":1,"claims":{}}', encoding="utf-8")
        try:
            failure = self.invoke("run", "--id", second, expected=2)
            self.assertIn("missing its claim", failure["error"])
            self.invoke("inspect", expected=2)
            self.assertFalse((self.run_path(second) / "run.log").exists())
        finally:
            ledger_path.write_text(original_ledger, encoding="utf-8")
        directory = self.run_path(first)
        held = directory.with_name(directory.name + ".held")
        self.assertTrue(directory.resolve().is_relative_to(self.project.resolve()))
        self.assertTrue(held.resolve().is_relative_to(self.project.resolve()))
        directory.rename(held)
        try:
            failure = self.invoke("inspect", expected=2)
            self.assertIn("missing run evidence", failure["error"])
            self.invoke("run", "--id", second, expected=2)
        finally:
            held.rename(directory)
        # A durable claim may precede the manifest's transition out of prepared.
        crash_ledger = json.loads(original_ledger)
        crash_ledger["claims"][second] = {"claimed_at": "2026-01-01T00:00:00+00:00"}
        ledger_path.write_text(json.dumps(crash_ledger), encoding="utf-8")
        inspected = command(self.project, "inspect", "--id", second)
        self.assertEqual(inspected["status"], "prepared")
        self.assertTrue(inspected["launch_claimed"])
        self.assertTrue(inspected["unresolved"])
        self.invoke("run", "--id", second, expected=2)
        self.assertFalse((self.run_path(second) / "run.log").exists())
        self.assertEqual(command(self.project, "inspect")["launch_claims_used"], 2)

    def test_mixed_restore_cannot_reopen_budget_with_retained_execution_files(self):
        self.protocol(lambda p: p["budget"].update(max_runs=1))
        launched = self.prepare("launched")
        other = self.prepare("unlaunched", "--replicate")
        directory = self.run_path(launched)
        manifest = directory / "manifest.json"
        prepared = manifest.read_bytes()
        command(self.project, "run", "--id", launched)
        log = (directory / "run.log").read_bytes()
        result = (directory / "result.json").read_bytes()
        manifest.write_bytes(prepared)
        ledger_path = self.project / ".research/launches.json"
        ledger_path.unlink()

        self.assertIn("missing its claim", self.invoke("run", "--id", other, expected=2)["error"])
        self.assertIn("missing its claim", self.invoke("inspect", expected=2)["error"])
        self.assertFalse((self.run_path(other) / "run.log").exists())
        self.assertFalse(ledger_path.exists())
        self.assertEqual(manifest.read_bytes(), prepared)
        self.assertEqual((directory / "run.log").read_bytes(), log)
        self.assertEqual((directory / "result.json").read_bytes(), result)

    def test_manifest_status_and_schema_versions_fail_with_json_errors(self):
        baseline = self.prepare("baseline")
        candidate = self.prepare("candidate", "--replicate")
        for run_id in (baseline, candidate):
            command(self.project, "run", "--id", run_id)
        path = self.run_path(candidate) / "manifest.json"
        original = path.read_text(encoding="utf-8")
        for field, value in (("status", []), ("status", "future-state"),
                             ("schema_version", True), ("schema_version", 999)):
            with self.subTest(field=field, value=value):
                changed = json.loads(original)
                changed[field] = value
                path.write_text(json.dumps(changed), encoding="utf-8")
                try:
                    self.invoke("inspect", "--id", candidate, expected=2)
                    self.invoke("compare", "--baseline", baseline, "--candidate", candidate, expected=2)
                finally:
                    path.write_text(original, encoding="utf-8")
        ledger_path = self.project / ".research/launches.json"
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        ledger["schema_version"] = True
        ledger_path.write_text(json.dumps(ledger), encoding="utf-8")
        self.invoke("inspect", expected=2)

    def test_nested_manifest_containers_reject_before_any_new_launch(self):
        baseline = self.prepare("valid-baseline")
        candidate = self.prepare("valid-candidate", "--replicate")
        for run_id in (baseline, candidate):
            command(self.project, "run", "--id", run_id)
        prepared = self.prepare("not-yet-launched", "--replicate")
        ledger_path = self.project / ".research/launches.json"
        ledger_before = ledger_path.read_bytes()
        missing = object()
        mutations = {
            "source": (missing, None, [], "malformed", 17),
            "evidence": (missing, None, [], "malformed", 17),
            "source.commit": (missing, None, [], 17, "", "bad\u0000commit"),
        }
        for run_id in (prepared, candidate):
            path = self.run_path(run_id) / "manifest.json"
            original = path.read_bytes()
            for field, values in mutations.items():
                for value in values:
                    with self.subTest(state=run_id == prepared, field=field,
                                      value="<missing>" if value is missing else value):
                        mutated = json.loads(original)
                        parent = mutated["source"] if field == "source.commit" else mutated
                        key = "commit" if field == "source.commit" else field
                        if value is missing:
                            del parent[key]
                        else:
                            parent[key] = value
                        path.write_text(json.dumps(mutated), encoding="utf-8")
                        try:
                            self.invoke("inspect", "--id", run_id, expected=2)
                            self.invoke("run", "--id", run_id, expected=2)
                            if run_id == candidate:
                                self.invoke("compare", "--baseline", baseline, "--candidate", candidate, expected=2)
                            self.assertEqual(ledger_before, ledger_path.read_bytes())
                            self.assertFalse((self.run_path(prepared) / "run.log").exists())
                        finally:
                            path.write_bytes(original)
        self.assertEqual(command(self.project, "compare", "--baseline", baseline,
                                 "--candidate", candidate)["outcome"], "no_improvement")

    def test_source_commit_is_validated_before_persisting_a_launch_claim(self):
        for index, value in enumerate((None, [], 17, "", "bad\u0000commit")):
            with self.subTest(value=value):
                self.project = make_project(Path(self.temporary.name) / f"commit-value-{index}")
                run_id = self.prepare("environment-value")
                path = self.run_path(run_id) / "manifest.json"
                original = path.read_bytes()
                mutated = json.loads(original)
                mutated["source"]["commit"] = value
                # Deliberately update the fixture checksum to reach the environment
                # value boundary. This is not a coherent-tampering security claim.
                inputs = {key: mutated[key] for key in ("source", "protocol_sha256", "data", "environment")}
                raw = json.dumps(inputs, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
                mutated["fingerprint"] = hashlib.sha256(raw).hexdigest()
                path.write_text(json.dumps(mutated), encoding="utf-8")
                try:
                    self.invoke("run", "--id", run_id, expected=2)
                    self.assertFalse((self.project / ".research/launches.json").exists())
                    self.assertFalse((self.run_path(run_id) / "run.log").exists())
                    self.assertFalse((self.run_path(run_id) / "result.json").exists())
                finally:
                    path.write_bytes(original)

    def test_comparison_rejects_exit_and_secondary_metric_type_lookalikes(self):
        evaluator = (
            "import sys\nfrom pathlib import Path\n"
            "Path(sys.argv[2]).write_text('{\"metrics\":{\"mse\":2,\"secondary\":1}}', encoding='utf-8')\n"
        )
        self.commit_file("evaluate.py", evaluator)
        baseline = self.prepare("baseline-types")
        candidate = self.prepare("candidate-types", "--replicate")
        for run_id in (baseline, candidate):
            command(self.project, "run", "--id", run_id)
        path = self.run_path(candidate) / "manifest.json"
        original = path.read_bytes()
        ledger_before = (self.project / ".research/launches.json").read_bytes()
        for field, value in (("exit_code", False), ("exit_code", 0.0), ("secondary", True)):
            with self.subTest(field=field, value=value):
                mutated = json.loads(original)
                if field == "secondary":
                    mutated["evidence"]["metrics"][field] = value
                else:
                    mutated[field] = value
                path.write_text(json.dumps(mutated), encoding="utf-8")
                try:
                    self.invoke("compare", "--baseline", baseline, "--candidate", candidate, expected=2)
                    integrity = command(self.project, "status")["artifact_integrity"]
                    self.assertEqual(integrity["experiment_artifacts"], "incomplete")
                    self.assertTrue(integrity["issues"])
                    self.assertEqual(ledger_before, (self.project / ".research/launches.json").read_bytes())
                finally:
                    path.write_bytes(original)
        # Numeric integer/float equivalence is permitted; Boolean substitution is not.
        numeric = json.loads(original)
        numeric["evidence"]["metrics"]["secondary"] = 1.0
        path.write_text(json.dumps(numeric), encoding="utf-8")
        self.assertEqual(command(self.project, "compare", "--baseline", baseline,
                                 "--candidate", candidate)["outcome"], "no_improvement")
        self.assertEqual(command(self.project, "status")["artifact_integrity"]["experiment_artifacts"], "verified")

        log = self.run_path(candidate) / "run.log"
        log.rename(log.with_suffix(".saved"))
        log.mkdir()
        invalid = self.invoke("compare", "--baseline", baseline, "--candidate", candidate, expected=2)
        self.assertIn("Log evidence changed", invalid["error"])
        path.write_text(json.dumps({**numeric, "exit_code": False}), encoding="utf-8")
        invalid = self.invoke("compare", "--baseline", baseline, "--candidate", candidate, expected=2)
        self.assertIn("Run is incomplete or has invalid evidence", invalid["error"])

    def test_advisory_metadata_preserves_claims_and_conservative_uncertainty(self):
        run_id = self.prepare("advisory-metadata")
        command(self.project, "run", "--id", run_id)
        path = self.run_path(run_id) / "manifest.json"
        original = json.loads(path.read_text(encoding="utf-8"))
        ledger_path = self.project / ".research/launches.json"
        original_ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        for value in (None, {}, [], False, 0, "uninterpreted"):
            with self.subTest(value=value):
                manifest = dict(original, status="launch_failed", cleanup=value)
                manifest.pop("process", None)
                path.write_text(json.dumps(manifest), encoding="utf-8")
                ledger = json.loads(json.dumps(original_ledger))
                ledger["claims"][run_id] = value
                ledger_path.write_text(json.dumps(ledger), encoding="utf-8")
                detail = command(self.project, "inspect", "--id", run_id)
                self.assertTrue(detail["launch_claimed"])
                self.assertTrue(detail["unresolved"])
                self.assertEqual(command(self.project, "inspect")["launch_claims_used"], 1)
                self.invoke("run", "--id", run_id, expected=2)

    def test_launch_observes_later_preflight_for_its_own_snapshot(self):
        storage = self.project / ".research"
        fixture = storage / "calibration.json"
        fixture.write_text('{"metrics":{"mse":1}}', encoding="utf-8")
        config = {"checks": [], "required_runs": 1, "result_fixture": ".research/calibration.json"}
        (storage / "preflight.json").write_text(json.dumps(config), encoding="utf-8")
        self.assertTrue(command(self.project, "preflight", "--run-checks")["ready"])
        first = self.prepare("recovered")
        second = self.prepare("earlier revision", "--replicate")
        fixture.unlink()
        self.assertFalse(command(self.project, "preflight", "--run-checks")["ready"])
        self.assertIn("later project preflight", self.invoke("run", "--id", first, expected=2)["error"])
        self.assertEqual(command(self.project, "inspect")["launch_claims_used"], 0)
        fixture.write_text('{"metrics":{"mse":1}}', encoding="utf-8")
        self.assertTrue(command(self.project, "preflight", "--run-checks")["ready"])
        requalified = json.loads((storage / "preflight-latest.json").read_bytes())["record_id"]
        self.assertEqual(command(self.project, "run", "--id", first)["status"], "completed")
        claim = json.loads((storage / "launches.json").read_bytes())["claims"][first]
        self.assertEqual(claim["preflight_record"], requalified)
        self.commit_file("other.txt", "Different experiment revision.\n")
        protocol_path = storage / "protocol.json"
        original = protocol_path.read_bytes()
        protocol_path.write_text("{", encoding="utf-8")
        failed = command(self.project, "preflight", "--run-checks")
        self.assertFalse(failed["ready"])
        self.assertIn("commit", failed["binding"])
        (storage / "preflight.json").unlink()
        unconfigured = command(self.project, "preflight", "--run-checks")
        self.assertFalse(unconfigured["ready"])
        self.assertEqual(unconfigured["project_checks"], "not_configured")
        self.assertEqual(unconfigured["binding"]["commit"], failed["binding"]["commit"])
        protocol_path.write_bytes(original)
        self.assertEqual(command(self.project, "run", "--id", second)["status"], "completed")

    def test_measurement_readers_verify_the_check_that_authorized_launch(self):
        storage = self.project / ".research"
        self.protocol(lambda p: p.update(reference_result={"value": 21, "absolute_tolerance": 0,
                                                           "unit": "squared response units", "source": "fixture"}))
        config = {"required_runs": 1, "result_fixture": None, "checks": [
            {"name": "calibration", "command": ["{python}", "-c", "print(1)"], "timeout_seconds": 8}]}
        (storage / "preflight.json").write_text(json.dumps(config), encoding="utf-8")
        command(self.project, "preflight", "--run-checks")
        baseline = self.prepare("baseline")
        command(self.project, "run", "--id", baseline)
        candidate = self.prepare("repeat", "--replicate")
        released = command(self.project, "preflight", "--run-checks")
        command(self.project, "run", "--id", candidate)
        compare = ("compare", "--baseline", baseline, "--candidate", candidate)
        verify = ("verify-result", "--id", candidate)
        command(self.project, *compare)
        command(self.project, *verify)
        log = self.project / released["checks"][0]["log"]
        log.write_text("different calibration record", encoding="utf-8")
        for action in (compare, verify):
            self.assertIn("Preflight log changed", self.invoke(*action, expected=2)["error"])
        ledger_path = storage / "launches.json"
        ledger = json.loads(ledger_path.read_bytes())
        ledger["claims"][candidate]["preflight_record"] = None
        ledger_path.write_text(json.dumps(ledger), encoding="utf-8")
        for action in (compare, verify):
            self.assertIn("Invalid preflight record identity", self.invoke(*action, expected=2)["error"])

    def test_changed_active_execution_caps_require_new_preparation(self):
        original_budget = json.loads((self.project / ".research/protocol.json").read_text(encoding="utf-8"))["budget"]
        run_id = self.prepare("prepared-budget")
        for change in ({"max_runs": 1}, {"timeout_seconds": 0.01}):
            with self.subTest(changed_cap=change):
                self.protocol(lambda p: p.update(budget={**original_budget, **change}))
                failure = self.invoke("run", "--id", run_id, expected=2)
                self.assertIn("prepare a new run", failure["error"])
                self.assertEqual(command(self.project, "inspect")["launch_claims_used"], 0)
                self.assertEqual(command(self.project, "inspect", "--id", run_id)["status"], "prepared")
                self.assertFalse((self.run_path(run_id) / "run.log").exists())
                self.assertFalse((self.run_path(run_id) / "result.json").exists())
        # Scientific metadata stays frozen; only changed execution caps block launch.
        self.protocol(lambda p: p.update(budget=original_budget, question="A changed active research question"))
        completed = command(self.project, "run", "--id", run_id)
        self.assertEqual(completed["status"], "completed")
        self.assertNotEqual(completed["protocol"]["question"], "A changed active research question")
        self.protocol(lambda p: p["budget"].update(max_runs=2))
        fresh = self.prepare("new-active-budget")
        command(self.project, "run", "--id", fresh)
        self.assertEqual(command(self.project, "inspect")["launch_claims_used"], 2)

    def test_git_discovery_cannot_attribute_live_checkout_data_to_snapshot(self):
        self.project = make_project(Path(self.temporary.name) / ("git" + os.pathsep + "project"))
        other = make_project(Path(self.temporary.name) / "other-project")
        self.commit_file("live_metric.txt", "123")
        evaluator = (
            "import json,os,subprocess,sys\nfrom pathlib import Path\n"
            "snapshot = Path(os.environ['RESEARCH_SOURCE_ROOT'])\n"
            "assert snapshot == Path.cwd()\n"
            "assert os.environ['RESEARCH_UNRELATED'] == 'preserved'\n"
            "print('snapshot_value=' + (snapshot / 'live_metric.txt').read_text(), flush=True)\n"
            "print('snapshot_commit=' + os.environ['RESEARCH_SOURCE_COMMIT'], flush=True)\n"
            "root = Path(subprocess.check_output(['git', 'rev-parse', '--show-toplevel'], text=True).strip())\n"
            "metric = int((root / 'live_metric.txt').read_text())\n"
            "Path(sys.argv[2]).write_text(json.dumps({'metrics': {'mse': metric}}))\n"
        )
        self.commit_file("evaluate.py", evaluator)
        self.protocol(lambda p: p["data_paths"].append("live_metric.txt"))
        # Inherited routing must not override the runner's explicit --project.
        inherited = dict(os.environ, GIT_DIR=str(other / ".git"), GIT_WORK_TREE=str(other),
                         RESEARCH_UNRELATED="preserved", GIT_CONFIG_COUNT="2",
                         GIT_CONFIG_KEY_0="safe.directory", GIT_CONFIG_VALUE_0=str(self.project),
                         GIT_CONFIG_KEY_1="safe.directory", GIT_CONFIG_VALUE_1=str(self.project) + "/*")
        prepared = subprocess.run(
            [sys.executable, str(RUNNER), "prepare", "--project", str(self.project), "--label", "git-aware"],
            env=inherited, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(prepared.returncode, 0, prepared.stderr)
        run_id = json.loads(prepared.stdout)["id"]
        recorded = command(self.project, "inspect", "--id", run_id)
        self.assertEqual(recorded["source"]["commit"], git(self.project, "rev-parse", "HEAD"))
        self.commit_file("live_metric.txt", "999")
        inherited.update(GIT_DIR=str(self.project / ".git"), GIT_WORK_TREE=str(self.project))
        executed = subprocess.run(
            [sys.executable, str(RUNNER), "run", "--project", str(self.project), "--id", run_id],
            env=inherited, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(executed.returncode, 1, executed.stderr or executed.stdout)
        result = json.loads(executed.stdout)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["evidence"]["status"], "invalid")
        self.assertFalse((self.run_path(run_id) / "result.json").exists())
        log = (self.run_path(run_id) / "run.log").read_text(encoding="utf-8")
        self.assertIn("snapshot_value=123", log)
        self.assertIn("snapshot_commit=" + recorded["source"]["commit"], log)
        self.assertIn("invalid gitfile format", log.lower())

    def test_integer_metric_improvement_preserves_exact_precision(self):
        self.protocol(lambda p: p["budget"].update(max_runs=16))
        cases = (
            (9007199254740993, 9007199254740992, "minimize", 1, "win"),
            (10 ** 400 + 1, 10 ** 400, "minimize", 1, "win"),
            (9007199254740995, 9007199254740994.0, "minimize", 2, "reject"),
            (10 ** 400, 1.0, "minimize", 1, "reject"),
            (3.0, 4, "maximize", 1, "win"),
            (6.0, 5.0, "minimize", 2, "no_improvement"),
            (7, 7.0, "minimize", 0, "no_improvement"),
        )
        for baseline_value, candidate_value, direction, threshold, outcome in cases:
            with self.subTest(baseline=baseline_value, candidate=candidate_value, direction=direction):
                self.protocol(lambda p: p["metric"].update(direction=direction, min_improvement=threshold))
                run_ids = []
                for value in (baseline_value, candidate_value):
                    payload = json.dumps({"metrics": {"mse": value}})
                    evaluator = "import sys\nfrom pathlib import Path\nPath(sys.argv[2]).write_text(" + repr(payload) + ", encoding='utf-8')\n"
                    self.commit_file("evaluate.py", evaluator)
                    run_id = self.prepare("numeric-metric")
                    command(self.project, "run", "--id", run_id)
                    run_ids.append(run_id)
                if outcome == "reject":
                    self.invoke("compare", "--baseline", run_ids[0], "--candidate", run_ids[1], expected=2)
                    continue
                comparison = command(self.project, "compare", "--baseline", run_ids[0], "--candidate", run_ids[1])
                self.assertEqual(comparison["baseline_value"], baseline_value)
                self.assertEqual(comparison["candidate_value"], candidate_value)
                self.assertEqual(comparison["absolute_improvement"], 0 if baseline_value == candidate_value else 1)
                self.assertEqual(comparison["outcome"], outcome)

    def test_deduplication_replication_and_launch_budget(self):
        self.protocol(lambda p: p["budget"].update(max_runs=1))
        first = command(self.project, "prepare", "--label", "first")
        reused = command(self.project, "prepare", "--label", "same-input")
        repeated = command(self.project, "prepare", "--label", "repeat", "--replicate")
        self.assertEqual(first["id"], reused["id"])
        self.assertTrue(reused["deduplicated"])
        self.assertNotEqual(first["id"], repeated["id"])
        command(self.project, "run", "--id", first["id"])
        self.invoke("run", "--id", repeated["id"], expected=2)
        overview = command(self.project, "inspect")
        self.assertEqual(overview["launch_claims_used"], 1)
        self.assertEqual(command(self.project, "inspect", "--id", repeated["id"])["status"], "prepared")

    def test_prepare_rechecks_a_reused_source_archive(self):
        run_id = self.prepare("saved source")
        directory = self.run_path(run_id)
        archive = directory / "source.zip"
        manifest = directory / "manifest.json"
        original_archive = archive.read_bytes()
        original_manifest = manifest.read_bytes()
        damaged_archive = b"incomplete saved archive"
        archive.write_bytes(damaged_archive)

        rejected = self.invoke("prepare", "--label", "same input", expected=2)
        self.assertIn("Source archive integrity check failed", rejected["error"])
        self.assertEqual(archive.read_bytes(), damaged_archive)
        self.assertEqual(manifest.read_bytes(), original_manifest)
        overview = command(self.project, "inspect")
        self.assertEqual(overview["launch_claims_used"], 0)
        self.assertEqual([run["id"] for run in overview["runs"]], [run_id])

        archive.write_bytes(original_archive)
        recovered = command(self.project, "prepare", "--label", "restored source")
        self.assertTrue(recovered["deduplicated"])
        self.assertEqual(recovered["id"], run_id)

    def test_invalid_metric_is_not_valid_evidence(self):
        self.protocol(lambda p: p["budget"].update(max_runs=5))
        baseline = self.prepare("valid")
        command(self.project, "run", "--id", baseline)
        for label, payload in (("nonfinite", '{"metrics":{"mse":NaN}}'),
                               ("missing", '{"metrics":{"other":0}}'),
                               ("boolean", '{"metrics":{"mse":true}}'),
                               ("malformed", '{"metrics":')):
            with self.subTest(case=label):
                evaluator = "import sys\nfrom pathlib import Path\nPath(sys.argv[2]).write_text(" + repr(payload) + ", encoding='utf-8')\n"
                self.commit_file("evaluate.py", evaluator)
                candidate = self.prepare(label)
                result = self.invoke("run", "--id", candidate, expected=1)
                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["exit_code"], 0)
                self.assertEqual(result["evidence"]["status"], "invalid")
                self.invoke("compare", "--baseline", baseline, "--candidate", candidate, expected=2)

    def test_nested_result_failure_preserves_completion_and_preflight_receipt(self):
        payload = '{"metrics":{"mse":1},"details":' + '[' * 2_000 + '0' + ']' * 2_000 + '}'
        # C decoder depth limits vary by platform. Exercise a real parser failure
        # with the stdlib Python scanner and an explicit test-only recursion limit.
        adapter = ("import json.scanner,runpy,sys\n"
                   "runner = runpy.run_path(sys.argv.pop(1), run_name='runner_under_test')\n"
                   "json.scanner.make_scanner = json.scanner.py_make_scanner\n"
                   "sys.setrecursionlimit(500)\nraise SystemExit(runner['main']())\n")
        def invoke_with_python_decoder(action, *args):
            return subprocess.run([sys.executable, "-c", adapter, str(RUNNER), action,
                                   "--project", str(self.project), *args],
                                  capture_output=True, text=True, encoding="utf-8", timeout=30, env=os.environ.copy())
        evaluator = ("import sys\nfrom pathlib import Path\nprint('nested writer completed')\n"
                     f"Path(sys.argv[2]).write_text({payload!r}, encoding='utf-8')\n")
        self.commit_file("evaluate.py", evaluator)
        run_id = self.prepare("nested-result")
        completed = invoke_with_python_decoder("run", "--id", run_id)
        directory = self.run_path(run_id)
        stored = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual((completed.returncode, stored["status"], stored.get("exit_code")),
                         (1, "completed", 0), completed.stderr or completed.stdout)
        self.assertEqual(json.loads(completed.stdout), stored)
        self.assertEqual(stored["evidence"]["status"], "invalid")
        self.assertIn("recursion", stored["evidence"]["reason"].lower())
        self.assertEqual((directory / "result.json").read_bytes(), payload.encode("utf-8"))
        self.assertIn("nested writer completed", (directory / "run.log").read_text(encoding="utf-8"))
        inspected = self.invoke("inspect", "--id", run_id, expected=0)
        self.assertTrue(inspected["launch_claimed"])
        self.assertFalse(inspected["unresolved"])
        configuration = {"checks": [], "required_runs": 0,
                         "result_fixture": f".research/runs/{run_id}/result.json"}
        (self.project / ".research/preflight.json").write_text(json.dumps(configuration), encoding="utf-8")
        checked = invoke_with_python_decoder("preflight", "--run-checks")
        self.assertEqual(checked.returncode, 0, checked.stderr or checked.stdout)
        preflight = json.loads(checked.stdout)
        self.assertFalse(preflight["ready"])
        self.assertIn("recursion", preflight["issue"].lower())
        latest = json.loads((self.project / ".research/preflight-latest.json").read_text(encoding="utf-8"))
        receipt = json.loads((self.project / ".research/records/entries" / (latest["record_id"] + ".json")).read_text(encoding="utf-8"))
        self.assertEqual(receipt["value"]["result"], preflight)
        self.assertEqual(command(self.project, "inspect")["launch_claims_used"], 1)

    def test_terminal_io_failure_preserves_completed_execution(self):
        adapter = (
            "import os,runpy,sys\nfrom pathlib import Path\n"
            "runner,target,fault=sys.argv[1:4]\nsys.argv=[runner,*sys.argv[4:]]\n"
            "code=runpy.run_path(runner,run_name='runner_under_test')\ntarget=Path(target).resolve()\n"
            "original_stat,original_open,original_fsync=os.stat,Path.open,os.fsync\nhits=0\n"
            "def failed_stat(path,*args,**kwargs):\n"
            " global hits\n result=original_stat(path,*args,**kwargs)\n"
            " if Path(path)==target:\n"
            "  hits+=1\n  raise PermissionError('Injected terminal metadata failure')\n"
            " return result\n"
            "def failed_open(path,mode='r',*args,**kwargs):\n"
            " global hits\n"
            " if path==target and mode=='rb':\n"
            "  hits+=1\n"
            "  if fault=='read-interrupt': raise KeyboardInterrupt()\n"
            "  raise PermissionError('Injected terminal log read failure')\n"
            " return original_open(path,mode,*args,**kwargs)\n"
            "def failed_fsync(fd):\n"
            " global hits\n opened=os.fstat(fd)\n"
            " try: target_stat=original_stat(target)\n"
            " except FileNotFoundError: return original_fsync(fd)\n"
            " if (opened.st_dev,opened.st_ino)==(target_stat.st_dev,target_stat.st_ino):\n"
            "  hits+=1\n"
            "  if fault=='interrupt': raise KeyboardInterrupt('Injected terminal log interruption')\n"
            "  raise OSError('Injected terminal log fsync failure')\n"
            " return original_fsync(fd)\n"
            "if fault=='metadata': os.stat=failed_stat\n"
            "elif fault in ('read', 'read-interrupt'): Path.open=failed_open\nelse: os.fsync=failed_fsync\n"
            "try: raise SystemExit(code['main']())\n"
            "finally: print('FAULT_HITS='+str(hits),file=sys.stderr)\n"
        )
        cases = (("metadata", "result.json", 0), ("read", "run.log", 0),
                 ("read-interrupt", "result.json", 0), ("read-interrupt", "run.log", 0),
                 ("fsync", "run.log", 0), ("interrupt", "run.log", 0), ("fsync", "run.log", 7))
        self.protocol(lambda value: value["budget"].update(max_runs=len(cases)))
        for fault, filename, exit_code in cases:
            with self.subTest(fault=fault, filename=filename, exit_code=exit_code):
                if exit_code:
                    self.protocol(lambda value: value.update(command=["{python}", "-c", "raise SystemExit(7)", "{result}"]))
                run_id = self.prepare(fault, "--replicate")
                directory = self.run_path(run_id)
                result = subprocess.run([sys.executable, "-c", adapter, str(RUNNER),
                                         str(directory / filename), fault, "run", "--project", str(self.project),
                                         "--id", run_id], capture_output=True, text=True, encoding="utf-8",
                                        timeout=30, env=os.environ.copy())
                stored = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
                self.assertEqual((result.returncode, stored["status"], stored.get("exit_code")),
                                 (1, "failed" if exit_code else "completed", exit_code), result.stderr or result.stdout)
                self.assertIn("FAULT_HITS=1", result.stderr)
                self.assertEqual(json.loads(result.stdout), stored)
                self.assertEqual(stored["evidence"]["status"], "invalid")
                reason = "KeyboardInterrupt" if fault == "read-interrupt" else "Injected terminal"
                if not exit_code:
                    self.assertIn(reason, stored["evidence"]["reason"])
                if filename == "run.log":
                    self.assertIn(reason, stored["log_error"])
                original = {name: (directory / name).read_bytes() for name in
                            (("run.log", "manifest.json") if exit_code else ("result.json", "run.log", "manifest.json"))}
                inspected = self.invoke("inspect", "--id", run_id, expected=0)
                self.assertTrue(inspected["launch_claimed"])
                self.assertEqual(inspected["unresolved"], bool(exit_code))
                self.invoke("run", "--id", run_id, expected=2)
                self.assertEqual({name: (directory / name).read_bytes() for name in original}, original)
        self.assertEqual(command(self.project, "inspect")["launch_claims_used"], len(cases))

    def test_preflight_validates_all_checks_before_running_the_first(self):
        storage = self.project / ".research"
        first = {"name": "marker", "command": ["{python}", "-c",
                 "from pathlib import Path; Path('.research/marker').touch()"], "timeout_seconds": 5}
        for last in (first, {**first, "name": "second", "command": []}):
            with self.subTest(last=last["name"]):
                config = {"checks": [first, last], "required_runs": 1, "result_fixture": None}
                (storage / "preflight.json").write_text(json.dumps(config), encoding="utf-8")
                result = self.invoke("preflight", "--run-checks", expected=0)
                self.assertFalse(result["ready"])
                self.assertIn("Invalid or duplicate preflight check", result["issue"])
                self.assertEqual(result["checks"], [])
                self.assertFalse((storage / "marker").exists())
                record = json.loads((storage / "preflight-latest.json").read_bytes())["record_id"]
                stored = json.loads((storage / "records/entries" / (record + ".json")).read_bytes())
                self.assertEqual(stored["value"]["result"], result)

    def test_preflight_log_failure_preserves_observed_check_exit(self):
        from test_evidence_stream import r
        project = self.project.resolve()
        storage = project / ".research"
        r.atomic_json(storage / "preflight.json", {"checks": [{"name": "failing check", "command": [
            "{python}", "-c", "print('preflight failed with seven'); raise SystemExit(7)"],
            "timeout_seconds": 5}], "required_runs": 1, "result_fixture": None})
        original_digest = r.file_digest

        def fail_log_digest(path):
            if path.parent == storage / "preflight-logs":
                raise PermissionError("Injected preflight log read failure")
            return original_digest(path)

        with mock.patch.object(r, "file_digest", side_effect=fail_log_digest):
            checked = r.preflight(project, storage, True)
        self.assertFalse(checked["ready"])
        self.assertIn("Injected preflight log", checked["issue"])
        self.assertEqual(len(checked["checks"]), 1)
        self.assertEqual((checked["checks"][0]["status"], checked["checks"][0]["exit_code"]), ("failed", 7))
        self.assertEqual(r.record_entries(storage)[-1]["result"], checked)
        log, = (storage / "preflight-logs").iterdir()
        self.assertIn(b"preflight failed with seven", log.read_bytes())
        self.invoke("prepare", "--label", "blocked", expected=2)
        self.assertEqual(command(self.project, "inspect")["launch_claims_used"], 0)

    def test_metric_names_preserve_completion_and_require_valid_utf8(self):
        for name, expected in (("\ud800", 1), ("误差😀", 0)):
            with self.subTest(metric_name=ascii(name)):
                payload = json.dumps({"metrics": {"mse": 1, name: 2}})
                evaluator = ("import sys\nfrom pathlib import Path\nprint('fixed writer completed')\n"
                             f"Path(sys.argv[2]).write_text({payload!r}, encoding='utf-8')\n")
                self.commit_file("evaluate.py", evaluator)
                run_id = self.prepare("metric-name")
                result = self.invoke("run", "--id", run_id, expected=expected)
                self.assertEqual((result["status"], result["exit_code"]), ("completed", 0))
                self.assertEqual(result["evidence"]["status"], "invalid" if expected else "valid")
                directory = self.run_path(run_id)
                self.assertEqual((directory / "result.json").read_bytes(), payload.encode("utf-8"))
                self.assertIn("fixed writer completed", (directory / "run.log").read_text(encoding="utf-8"))
                inspected = self.invoke("inspect", "--id", run_id, expected=0)
                self.assertTrue(inspected["launch_claimed"])
                self.assertFalse(inspected["unresolved"])

    @unittest.skipUnless(os.name == "nt", "Windows executable lookup ignores child cwd")
    def test_relative_executable_launches_from_captured_source(self):
        binary = self.project / "bin" / "writer.exe"
        binary.parent.mkdir()
        binary.write_bytes((Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe").read_bytes())
        self.commit_file("write-result.cmd", '@echo off\n> "%~1" echo {"metrics":{"mse":1}}\n')
        git(self.project, "add", "bin/writer.exe")
        git(self.project, "commit", "-m", "Capture fixed native writer")
        self.protocol(lambda p: p.update(command=["bin/writer.exe", "/d", "/c", "write-result.cmd", "{result}"]))
        config = {"required_runs": 1, "result_fixture": None, "checks": [{"name": "local writer", "timeout_seconds": 5,
                  "command": ["bin/writer.exe", "/d", "/c", "write-result.cmd", ".research/check-result.json"]}]}
        (self.project / ".research/preflight.json").write_text(json.dumps(config), encoding="utf-8")
        checked = self.invoke("preflight", "--run-checks", expected=0)
        self.assertTrue(checked["ready"], checked)
        self.assertEqual(json.loads((self.project / ".research/check-result.json").read_bytes()), {"metrics": {"mse": 1}})
        run_id = self.prepare("relative-native-writer")
        completed = subprocess.run([sys.executable, str(RUNNER), "run", "--project", str(self.project), "--id", run_id],
                                   cwd=self.temporary.name, capture_output=True, text=True, encoding="utf-8",
                                   timeout=30, env=os.environ.copy())
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        result = json.loads(completed.stdout)
        self.assertEqual((result["status"], result["exit_code"]), ("completed", 0))
        self.assertEqual(result["evidence"]["metrics"], {"mse": 1})
        self.assertEqual(command(self.project, "inspect")["launch_claims_used"], 1)

    def test_unavailable_preflight_check_keeps_first_result_and_blocks_prepare(self):
        checks = [{"name": name, "command": argv, "timeout_seconds": 5} for name, argv in
                  (("first", ["{python}", "-c", "print('ready')"]), ("missing", ["./bin/absent"]),
                   ("later", ["{python}", "-c", "pass"]))]
        config = {"required_runs": 1, "result_fixture": None, "checks": checks}
        (self.project / ".research/preflight.json").write_text(json.dumps(config), encoding="utf-8")
        result = self.invoke("preflight", "--run-checks", expected=0)
        self.assertFalse(result["ready"])
        self.assertEqual(result["project_checks"], "failed")
        first, missing = result["checks"]
        self.assertEqual((first["status"], first["exit_code"]), ("passed", 0))
        self.assertEqual((self.project / first["log"]).read_bytes().strip(), b"ready")
        self.assertEqual((missing["name"], missing["status"], missing["exit_code"]), ("missing", "error", None))
        self.assertNotIn("log", missing)
        self.assertIn("preflight", self.invoke("prepare", "--label", "blocked", expected=2)["error"])
        self.assertEqual(command(self.project, "inspect")["launch_claims_used"], 0)

    def test_concurrent_run_claims_enforce_single_launch_and_project_budget(self):
        for distinct in (False, True):
            with self.subTest(distinct_run_ids=distinct):
                if distinct:
                    self.project = make_project(Path(self.temporary.name) / "distinct-runs")
                marker = Path(self.temporary.name) / f"launches-{distinct}.txt"
                evaluator = (
                    "import sys,time\nfrom pathlib import Path\n"
                    f"with Path({str(marker)!r}).open('a') as stream: stream.write('launch\\n')\n"
                    "time.sleep(0.3)\n"
                    "Path(sys.argv[2]).write_text('{\"metrics\":{\"mse\":1}}')\n"
                )
                self.commit_file("evaluate.py", evaluator)
                self.protocol(lambda p: p["budget"].update(max_runs=1))
                first = self.prepare("first")
                second = self.prepare("second", "--replicate") if distinct else first
                processes = [subprocess.Popen(
                    [sys.executable, str(RUNNER), "run", "--project", str(self.project), "--id", run_id],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=os.environ.copy(),
                ) for run_id in (first, second)]
                try:
                    outputs = [process.communicate(timeout=15) for process in processes]
                finally:
                    for process in processes:
                        if process.poll() is None:
                            process.kill()
                            process.communicate(timeout=5)
                self.assertEqual(sorted(process.returncode for process in processes), [0, 2], outputs)
                self.assertEqual(marker.read_text(encoding="utf-8").splitlines(), ["launch"])
                overview = command(self.project, "inspect")
                self.assertEqual(overview["launch_claims_used"], 1)
                self.assertEqual(sum(run["launch_claimed"] for run in overview["runs"]), 1)

    def test_protocol_changes_make_runs_incomparable(self):
        baseline = self.prepare("original-protocol")
        command(self.project, "run", "--id", baseline)
        self.protocol(lambda p: p["comparability"].update(split="a different split"))
        candidate = self.prepare("changed-protocol")
        command(self.project, "run", "--id", candidate)
        self.invoke("compare", "--baseline", baseline, "--candidate", candidate, expected=2)

    def test_data_changes_make_runs_incomparable(self):
        baseline = self.prepare("original-data")
        command(self.project, "run", "--id", baseline)
        self.assertIn("frozen protocol", self.invoke("verify-result", "--id", baseline, expected=2)["error"])
        data = json.loads((self.project / "data.json").read_text(encoding="utf-8"))
        data["test"][0][1] += 1
        self.commit_file("data.json", json.dumps(data) + "\n")
        candidate = self.prepare("changed-data")
        command(self.project, "run", "--id", candidate)
        self.invoke("compare", "--baseline", baseline, "--candidate", candidate, expected=2)

    def test_pinned_data_frozen_reference_and_resume(self):
        pinned = hashlib.sha256((self.project / "data.json").read_bytes()).hexdigest()
        ref = {"value": 20.5, "absolute_tolerance": 0.5, "unit": "squared response", "source": "fixed test oracle"}
        self.protocol(lambda p: p.update(expected_data_sha256={"data.json": "0" * 64}, reference_result=ref))
        failure = self.invoke("prepare", "--label", "wrong-data", expected=2)
        self.assertIn("SHA-256 mismatch for data.json", failure["error"])
        self.assertEqual(command(self.project, "inspect")["runs"], [])
        first, = command(self.project, "reconcile")["runner"]["input_failures"]
        self.assertIn(first["id"], failure["error"])
        self.assertEqual(first["source_commit"], git(self.project, "rev-parse", "HEAD"))
        self.assertIn(pinned, first["error"])
        self.protocol(lambda p: p["expected_data_sha256"].update({"data.json": pinned}))
        run_id = self.prepare("mean", "--hypothesis", "Mean MSE is 21")
        completed = command(self.project, "run", "--id", run_id)
        self.protocol(lambda p: p["reference_result"].update(value=0))
        audit = command(self.project, "verify-result", "--id", run_id)
        self.assertEqual((audit["observed"], audit["outcome"], audit["reference_result"]), (21, "within_tolerance", ref))
        self.assertEqual(audit["result_sha256"], completed["evidence"]["result_sha256"])
        state = command(self.project, "reconcile")["runner"]
        self.assertEqual(state["budget"], {"max_runs": 4, "used": 1, "remaining": 3})
        self.assertEqual(state["active_protocol"]["reference_result"]["value"], 0)
        self.assertNotEqual(state["active_protocol"]["protocol_sha256"], audit["protocol_sha256"])
        self.assertEqual(state["runs"][0]["data"][0]["sha256"], pinned)
        self.assertEqual(state["runs"][0]["hypothesis"], "Mean MSE is 21")
        self.assertEqual(state["runs"][0]["protocol_sha256"], audit["protocol_sha256"])
        self.assertEqual(state["input_failures"], [first])
        self.protocol(lambda p: p["reference_result"].update(absolute_tolerance=-1))
        damaged = command(self.project, "reconcile")["runner"]
        self.assertIsNone(damaged["active_protocol"])
        self.assertIn("absolute_tolerance", damaged["protocol_issue"])
        self.assertEqual(damaged["runs"], state["runs"])
        self.assertIn("absolute_tolerance", self.invoke("prepare", "--label", "bad-ref", expected=2)["error"])
        self.protocol(lambda p: p.update(question="\ud800", reference_result=ref))
        damaged = command(self.project, "reconcile")["runner"]
        self.assertIsNone(damaged["active_protocol"])
        self.assertIn("surrogate", damaged["protocol_issue"].lower())
        self.assertEqual(damaged["runs"], state["runs"])
        (self.project / ".research/records/ledger.json").write_text("[]", encoding="utf-8")
        partial = command(self.project, "reconcile")["runner"]
        self.assertIsNone(partial["input_failures"])
        self.assertIn("record ledger", partial["input_failure_issue"])
        self.assertEqual(partial["runs"], state["runs"])

    def test_decimal_tolerance_has_inclusive_endpoints(self):
        self.protocol(lambda p: p.update(reference_result={"value": 0.3, "absolute_tolerance": 0.1,
                                                          "unit": "response", "source": "decimal oracle"}))
        for observed, outcome in ((0.4, "within_tolerance"), (0.4000000000000001, "outside_tolerance")):
            with self.subTest(observed=observed):
                result = json.dumps({"metrics": {"mse": observed}})
                self.commit_file("evaluate.py", "import sys\nfrom pathlib import Path\n"
                                 f"Path(sys.argv[-1]).write_text({result!r})\n")
                run_id = self.prepare()
                command(self.project, "run", "--id", run_id)
                self.assertEqual(command(self.project, "verify-result", "--id", run_id)["outcome"], outcome)

    def test_reference_comparison_keeps_large_integer_precision(self):
        self.commit_file("evaluate.py", "import json, sys\nfrom pathlib import Path\n"
                         "Path(sys.argv[-1]).write_text(json.dumps({'metrics': {'mse': 2**53 + 1}}))\n")
        self.protocol(lambda p: p.update(reference_result={"value": float(2**53), "absolute_tolerance": 0.5,
                                                          "unit": "count", "source": "integer oracle"}))
        run_id = self.prepare()
        command(self.project, "run", "--id", run_id)
        result = command(self.project, "verify-result", "--id", run_id)
        self.assertEqual((result["observed"], result["outcome"]), (2**53 + 1, "outside_tolerance"))

    def test_tampered_source_is_rejected_before_launch(self):
        run_id = self.prepare()
        with (self.run_path(run_id) / "source.zip").open("ab") as archive:
            archive.write(b"changed after prepare")
        self.invoke("run", "--id", run_id, expected=2)
        self.assertFalse((self.run_path(run_id) / "result.json").exists())
        self.assertEqual(command(self.project, "inspect")["launch_claims_used"], 0)

    def test_changed_results_cannot_be_compared_as_original_evidence(self):
        self.protocol(lambda p: p.update(reference_result={"value": 21, "absolute_tolerance": 0,
                                                          "unit": "squared response", "source": "fixed baseline"}))
        baseline = self.prepare("baseline")
        candidate = self.prepare("replica", "--replicate")
        command(self.project, "run", "--id", baseline)
        command(self.project, "run", "--id", candidate)
        same = command(self.project, "compare", "--baseline", baseline, "--candidate", candidate)
        self.assertEqual(same["outcome"], "no_improvement")
        log = self.run_path(candidate) / "run.log"
        original_log = log.read_bytes()
        log.write_bytes(original_log + b"changed after completion")
        self.invoke("compare", "--baseline", baseline, "--candidate", candidate, expected=2)
        self.assertIn("Log evidence changed", self.invoke("verify-result", "--id", candidate, expected=2)["error"])
        log.write_bytes(original_log)
        (self.run_path(candidate) / "result.json").write_text('{"metrics":{"mse":0}}\n', encoding="utf-8")
        self.invoke("compare", "--baseline", baseline, "--candidate", candidate, expected=2)
        self.assertIn("Result evidence changed", self.invoke("verify-result", "--id", candidate, expected=2)["error"])

    def test_completed_readers_preserve_result_metric_types(self):
        self.protocol(lambda p: p.update(
            metric={"name": "mse", "direction": "maximize", "min_improvement": 1},
            reference_result={"value": 2**53, "absolute_tolerance": 0, "unit": "fixture units",
                              "source": "integer oracle"},
        ))
        ids = []
        for value in (float(2**53), 2**53 + 1):
            payload = json.dumps({"metrics": {"mse": value}})
            self.commit_file("evaluate.py", "import sys\nfrom pathlib import Path\n"
                             f"Path(sys.argv[2]).write_text({payload!r}, encoding='utf-8')\n")
            run_id = self.prepare("typed-metric")
            command(self.project, "run", "--id", run_id)
            ids.append(run_id)

        verify = ("verify-result", "--id", ids[0])
        compare = ("compare", "--baseline", ids[0], "--candidate", ids[1])
        self.assertEqual(command(self.project, *verify)["outcome"], "within_tolerance")
        self.assertIn("Mixed integer/float", self.invoke(*compare, expected=2)["error"])

        path = self.run_path(ids[0]) / "manifest.json"
        manifest = json.loads(path.read_bytes())
        self.assertIs(type(manifest["evidence"]["metrics"]["mse"]), float)
        manifest["evidence"]["metrics"]["mse"] = 2**53
        path.write_text(json.dumps(manifest), encoding="utf-8")
        for action in (verify, compare):
            with self.subTest(action=action[0]):
                self.assertIn("Result evidence changed", self.invoke(*action, expected=2)["error"])
        integrity = command(self.project, "status")["artifact_integrity"]
        self.assertEqual(integrity["experiment_artifacts"], "incomplete")

    def test_completed_readers_bind_result_to_recorded_launch_claim(self):
        self.protocol(lambda p: p.update(reference_result={"value": 0, "absolute_tolerance": 0,
                                                           "unit": "squared response units", "source": "fixture"}))
        baseline = self.prepare("baseline")
        command(self.project, "run", "--id", baseline)
        self.commit_file("model.json", '{"method":"linear"}\n')
        candidate = self.prepare("candidate")
        command(self.project, "run", "--id", candidate)
        ledger_path = self.project / ".research/launches.json"
        original = ledger_path.read_bytes()
        ledger = json.loads(original)
        compare = ("compare", "--baseline", baseline, "--candidate", candidate)
        verify = ("verify-result", "--id", candidate)
        self.assertEqual(command(self.project, *compare)["outcome"], "win")
        self.assertEqual(command(self.project, *verify)["outcome"], "within_tolerance")

        try:
            for claim in (ledger["claims"][baseline], {}):
                with self.subTest(claim=claim):
                    ledger["claims"][candidate] = claim
                    ledger_path.write_text(json.dumps(ledger), encoding="utf-8")
                    for action in (compare, verify):
                        self.assertIn("does not match its recorded launch claim", self.invoke(*action, expected=2)["error"])
                    detail = command(self.project, "inspect", "--id", candidate)
                    self.assertEqual(detail["status"], "completed")
                    self.assertTrue(detail["launch_claimed"])
                    status = command(self.project, "status")
                    self.assertEqual(status["execution"]["launch_claims_used"], 2)
                    self.assertEqual(status["artifact_integrity"]["experiment_artifacts"], "incomplete")
        finally:
            ledger_path.write_bytes(original)
        self.assertEqual(command(self.project, *compare)["outcome"], "win")
        status = command(self.project, "status")
        self.assertEqual(status["artifact_integrity"]["experiment_artifacts"], "verified")

    def test_snapshot_binds_manifest_commit_to_git_archive(self):
        self.protocol(lambda p: p.update(reference_result={"value": 0, "absolute_tolerance": 0,
                                                           "unit": "squared response units", "source": "fixture"}))
        baseline_commit = git(self.project, "rev-parse", "HEAD")
        baseline = self.prepare("baseline")
        command(self.project, "run", "--id", baseline)
        self.commit_file("model.json", '{"method":"linear"}\n')
        candidate = self.prepare("candidate")
        command(self.project, "run", "--id", candidate)
        pending = self.prepare("pending", "--replicate")
        compare = ("compare", "--baseline", baseline, "--candidate", candidate)
        verify = ("verify-result", "--id", candidate)
        self.assertEqual(command(self.project, *compare)["outcome"], "win")
        self.assertEqual(command(self.project, *verify)["outcome"], "within_tolerance")
        self.assertEqual(command(self.project, "status")["artifact_integrity"]["experiment_artifacts"], "verified")

        originals = {}
        ledger = self.project / ".research/launches.json"
        claims = ledger.read_bytes()
        try:
            for run_id in (candidate, pending):
                path = self.run_path(run_id) / "manifest.json"
                originals[path] = path.read_bytes()
                manifest = json.loads(originals[path])
                self.assertNotEqual(manifest["source"]["commit"], baseline_commit)
                manifest["source"]["commit"] = baseline_commit
                inputs = {key: manifest[key] for key in ("source", "protocol_sha256", "data", "environment")}
                manifest["fingerprint"] = hashlib.sha256(
                    json.dumps(inputs, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
                ).hexdigest()
                path.write_text(json.dumps(manifest), encoding="utf-8")

            mismatch = "Source archive commit does not match the run manifest"
            for action in (compare, verify, ("run", "--id", pending)):
                with self.subTest(action=action[0]):
                    self.assertIn(mismatch, self.invoke(*action, expected=2)["error"])
            status = command(self.project, "status")
            self.assertEqual(status["artifact_integrity"]["experiment_artifacts"], "incomplete")
            self.assertIn(mismatch, status["artifact_integrity"]["issues"])
            self.assertEqual(command(self.project, "inspect", "--id", pending)["status"], "prepared")
            self.assertEqual(ledger.read_bytes(), claims)
        finally:
            for path, raw in originals.items():
                path.write_bytes(raw)

        self.assertEqual(command(self.project, *compare)["outcome"], "win")
        self.assertEqual(command(self.project, *verify)["outcome"], "within_tolerance")
        self.assertEqual(command(self.project, "status")["artifact_integrity"]["experiment_artifacts"], "verified")


    def test_completed_readers_recheck_frozen_reconciliation(self):
        self.protocol(lambda p: p.update(reference_result={"value": 21, "absolute_tolerance": 0,
                                                           "unit": "squared response units", "source": "fixture"}))
        context, obligation = self.inherited_review()
        self.disposition(context, "context")
        self.verify_inherited(obligation)
        baseline = self.prepare("reviewed-original")
        old_run = command(self.project, "run", "--id", baseline)

        protected = "Replacement calibration for the later synthetic source.\n"
        self.commit_file("protected.txt", protected)
        self.commit_file("model.json", '{"method":"linear"}\n')
        (self.project / ".research/reference.txt").write_text(protected, encoding="utf-8")
        self.verify_inherited(obligation)
        candidate = self.prepare("reviewed-replacement")
        later_run = command(self.project, "run", "--id", candidate)
        self.assertNotEqual(old_run["reconciliation"], later_run["reconciliation"])

        compare = ("compare", "--baseline", baseline, "--candidate", candidate)
        verify = ("verify-result", "--id", baseline)
        self.assertEqual(command(self.project, *compare)["outcome"], "win")
        self.assertEqual(command(self.project, *verify)["outcome"], "within_tolerance")
        self.assertEqual(command(self.project, "status")["artifact_integrity"]["experiment_artifacts"], "verified")

        path = self.run_path(baseline) / "manifest.json"
        original = path.read_bytes()
        first = json.loads(original)
        ledger = self.project / ".research/launches.json"
        claims = ledger.read_bytes()
        try:
            # Both receipts are valid, but each observation belongs to its own archive.
            wrong_source = dict(first, reconciliation=later_run["reconciliation"])
            path.write_text(json.dumps(wrong_source), encoding="utf-8")
            mismatch = "Reconciliation does not match prepared source: protected.txt"
            for args in (compare, verify):
                with self.subTest(action=args[0]):
                    self.assertIn(mismatch, self.invoke(*args, expected=2)["error"])
            integrity = command(self.project, "status")["artifact_integrity"]
            self.assertEqual(integrity["experiment_artifacts"], "incomplete")
            self.assertIn(mismatch, integrity["issues"])
            self.assertEqual(command(self.project, "inspect", "--id", baseline)["status"], "completed")
            self.assertEqual(ledger.read_bytes(), claims)
        finally:
            path.write_bytes(original)

        self.assertEqual(command(self.project, *compare)["outcome"], "win")
        self.assertEqual(command(self.project, *verify)["outcome"], "within_tolerance")
        self.assertEqual(command(self.project, "status")["artifact_integrity"]["experiment_artifacts"], "verified")

        # Older completed runs can lack the recorded entry receipt altogether.
        legacy = {key: value for key, value in first.items() if key != "reconciliation"}
        try:
            path.write_text(json.dumps(legacy), encoding="utf-8")
            self.assertEqual(command(self.project, *compare)["outcome"], "win")
            self.assertEqual(command(self.project, *verify)["outcome"], "within_tolerance")
        finally:
            path.write_bytes(original)


    def test_completed_and_unresolved_claims_are_never_relaunched(self):
        run_id = self.prepare()
        command(self.project, "run", "--id", run_id)
        directory = self.run_path(run_id)
        original_log = (directory / "run.log").read_bytes()
        original_result = (directory / "result.json").read_bytes()
        self.invoke("run", "--id", run_id, expected=2)
        # Simulate a stale on-disk state from an interrupted supervisor. No PID is used.
        path = directory / "manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["status"] = "running"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        inspected = command(self.project, "inspect", "--id", run_id)
        self.assertTrue(inspected["unresolved"])
        self.assertTrue(inspected["launch_claimed"])
        self.invoke("run", "--id", run_id, expected=2)
        self.assertEqual(command(self.project, "inspect")["launch_claims_used"], 1)
        self.assertEqual((directory / "run.log").read_bytes(), original_log)
        self.assertEqual((directory / "result.json").read_bytes(), original_result)

    def test_timeout_stops_the_owned_child_tree(self):
        marker = Path(self.temporary.name) / "child-survived.txt"
        started = Path(self.temporary.name) / "child-started.txt"
        heartbeat = Path(self.temporary.name) / "child-heartbeat.txt"
        release = Path(self.temporary.name) / "child-release.txt"
        expired = Path(self.temporary.name) / "child-expired.txt"
        parent = ("import subprocess,sys,time\nsubprocess.Popen([sys.executable, '-c', "
                  + repr(RELEASE_GATED_WORKER) + ", *sys.argv[2:]])\ntime.sleep(30)\n")
        self.commit_file("timeout.py", parent)
        def configure(protocol):
            protocol["command"] = ["{python}", "timeout.py", "{result}", str(started),
                                   str(heartbeat), str(release), str(marker), str(expired)]
            protocol["budget"]["timeout_seconds"] = 1
        self.protocol(configure)
        run_id = self.prepare("timeout")
        result = {}
        try:
            result = self.invoke("run", "--id", run_id, expected=1)
            self.assertFalse(marker.exists(), "Child wrote before release")
            release.write_text("observe after cleanup", encoding="utf-8")
            self.assertEqual(result["status"], "timed_out")
            self.assertEqual(result["evidence"]["status"], "invalid")
            self.assertTrue(started.exists(), "Child did not start, so cleanup was not exercised")
            self.assertTrue(result["cleanup"]["direct_child_reaped"])
            self.assertEqual(result["cleanup"]["descendant_state"], "unknown")
            self.assertNotIn("tree_termination_confirmed", result["cleanup"])
            self.assertTrue(command(self.project, "inspect", "--id", run_id)["unresolved"])
            self.invoke("run", "--id", run_id, expected=2)
        finally:
            # A surviving fixture child must also be released after an earlier assertion fails.
            release.write_text("stop", encoding="utf-8")
            deadline = time.monotonic() + 3
            while not marker.exists() and not expired.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertFalse(expired.exists(), "Child expired; cleanup observation is invalid")
            self.assertFalse(marker.exists(), f"Child responded after timeout cleanup: {result.get('cleanup')}")

    @unittest.skipIf(os.name == "nt", "POSIX detached-process regression")
    def test_detached_child_demonstrates_why_descendant_state_stays_unknown(self):
        started = Path(self.temporary.name) / "detached-started.txt"
        marker = Path(self.temporary.name) / "detached-completed.txt"
        child = "import sys,time; from pathlib import Path; Path(sys.argv[1]).write_text('started'); time.sleep(1); Path(sys.argv[2]).write_text('completed')"
        parent = (
            "import subprocess,sys,time\n"
            "subprocess.Popen([sys.executable, '-c', " + repr(child) + ", sys.argv[2], sys.argv[3]], "
            "start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
            "time.sleep(30)\n"
        )
        self.commit_file("detached.py", parent)
        def configure(protocol):
            protocol["command"] = ["{python}", "detached.py", "{result}", str(started), str(marker)]
            protocol["budget"]["timeout_seconds"] = 0.5
        self.protocol(configure)
        run_id = self.prepare("detached-child")
        result = self.invoke("run", "--id", run_id, expected=1)
        # The detached child exits itself after one second; wait before fixture cleanup.
        time.sleep(1.2)
        self.assertTrue(started.exists())
        self.assertTrue(marker.exists(), "Detached child did not exercise the unsupported cleanup scope")
        self.assertTrue(result["cleanup"]["signal_succeeded"])
        self.assertTrue(result["cleanup"]["direct_child_reaped"])
        self.assertEqual(result["cleanup"]["descendant_state"], "unknown")
        self.assertTrue(command(self.project, "inspect", "--id", run_id)["unresolved"])

    def test_failed_foreground_evaluator_leaves_descendants_unresolved(self):
        started = Path(self.temporary.name) / "worker-started.txt"
        heartbeat = Path(self.temporary.name) / "worker-heartbeat.txt"
        release = Path(self.temporary.name) / "worker-release.txt"
        finished = Path(self.temporary.name) / "worker-finished.txt"
        expired = Path(self.temporary.name) / "worker-expired.txt"
        evaluator = (
            "import os,subprocess,sys,threading,time\nfrom pathlib import Path\n"
            "def fail_after_start():\n"
            " deadline = time.monotonic() + 5\n"
            " while not Path(sys.argv[2]).exists() and time.monotonic() < deadline: time.sleep(0.01)\n"
            " os._exit(3)\n"
            "threading.Thread(target=fail_after_start, daemon=True).start()\n"
            "subprocess.run([sys.executable, '-c', " + repr(RELEASE_GATED_WORKER)
            + ", *sys.argv[2:]], check=True)\n"
        )
        self.commit_file("failed.py", evaluator)
        self.protocol(lambda p: p.update(command=["{python}", "failed.py", "{result}",
                                                 str(started), str(heartbeat), str(release), str(finished), str(expired)]))
        run_id = self.prepare("failed-foreground-evaluator")
        try:
            result = self.invoke("run", "--id", run_id, expected=1)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["exit_code"], 3)
            self.assertTrue(started.exists())
            self.assertFalse(finished.exists())
            detail = command(self.project, "inspect", "--id", run_id)
            overview = command(self.project, "inspect")
            self.assertTrue(detail["unresolved"])
            self.assertTrue(overview["runs"][0]["unresolved"])
            self.assertEqual(overview["launch_claims_used"], 1)
            # Observe progress after inspection instead of racing the worker's next write.
            heartbeats = set()
            deadline = time.monotonic() + 1
            while len(heartbeats) < 2 and time.monotonic() < deadline:
                sample = heartbeat.read_text()
                if sample:
                    heartbeats.add(sample)
                time.sleep(0.02)
            self.assertEqual(len(heartbeats), 2, "Worker did not make progress after inspection")
            self.assertFalse(finished.exists(), "Worker should remain held until the test releases it")
            self.assertFalse(expired.exists(), "Worker expired before the survivor observation")
            self.invoke("run", "--id", run_id, expected=2)
        finally:
            release.write_text("stop", encoding="utf-8")
            deadline = time.monotonic() + 3
            while not finished.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertFalse(expired.exists(), "Worker expired instead of responding to release")
            self.assertTrue(finished.exists(), "Worker did not finish after the test released it")

    def test_inspect_preserves_cleanup_uncertainty_in_detail_and_list(self):
        run_id = self.prepare("cleanup-state")
        command(self.project, "run", "--id", run_id)
        path = self.run_path(run_id) / "manifest.json"
        original = json.loads(path.read_text(encoding="utf-8"))
        for status in ("failed", "timed_out", "interrupted", "launch_failed"):
            for cleanup in (None, {}, {"tree_termination_confirmed": False}, {"tree_termination_confirmed": True}):
                with self.subTest(status=status, cleanup=cleanup):
                    manifest = dict(original, status=status, exit_code=-9 if status == "failed" else original["exit_code"])
                    manifest.pop("process", None)
                    if cleanup is not None:
                        manifest["cleanup"] = cleanup
                    path.write_text(json.dumps(manifest), encoding="utf-8")
                    expected = True  # Even a legacy true claim cannot certify detached descendants.
                    if status == "launch_failed" and cleanup is None:
                        expected = False  # Spawn failed before any child handle existed.
                    detail = command(self.project, "inspect", "--id", run_id)
                    listed = command(self.project, "inspect")["runs"][0]
                    self.assertEqual(detail["unresolved"], expected)
                    self.assertEqual(listed["unresolved"], expected)


class DemoTests(unittest.TestCase):
    def test_git_output_preserves_unicode_with_legacy_default_encoding(self):
        with tempfile.TemporaryDirectory(prefix="evrik-demo-git-") as temporary:
            project = Path(temporary) / "名"
            project.mkdir()
            with mock.patch("subprocess._text_encoding", return_value="cp1252"):
                output = git(project, "init", "-b", "main")
            self.assertIn("名", output)
            self.assertEqual(git(project, "rev-parse", "--is-inside-work-tree"), "true")

    def test_complete_demo_emits_a_traceable_report(self):
        with tempfile.TemporaryDirectory(prefix="evrik-demo-test-") as temporary:
            result = subprocess.run(
                [sys.executable, str(ROOT / "examples/run_demo.py"), "--workspace", str(Path(temporary) / "demo")],
                capture_output=True, text=True, timeout=45, env=os.environ.copy(),
            )
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            output = json.loads(result.stdout)
            report = json.loads(Path(output["report"]).read_text(encoding="utf-8"))
            self.assertEqual(report["comparison"]["baseline_value"], 21.0)
            self.assertEqual(report["comparison"]["candidate_value"], 0.0)
            self.assertEqual(report["comparison"]["outcome"], "win")
            self.assertEqual(report["baseline"]["evidence"]["status"], "valid")
            self.assertEqual(report["candidate"]["evidence"]["status"], "valid")
            self.assertEqual(report["reference_agreement"]["baseline"]["outcome"], "outside_tolerance")
            self.assertEqual(report["reference_agreement"]["candidate"]["outcome"], "within_tolerance")


class EvidenceTests(unittest.TestCase):
    """Real CLI operations with explicitly synthetic native hook envelopes."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="research evidence ")
        self.addCleanup(self.temporary.cleanup)
        self.project = Path(self.temporary.name) / "project café's files"
        self.project.mkdir()
        self.session = "11111111-1111-4111-8111-111111111111"
        self.env = dict(os.environ, CODEX_THREAD_ID=self.session, CODEX_SESSION_ID=self.session,
                        PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
        self.report = self.project / "report.md"
        self.report.write_text("Source/access table: public source; locator retained.\n", encoding="utf-8")

    def invoke(self, operation, *args, expected=0, env=None):
        # Preserve the historical transport's regression fixtures. The default
        # streaming transport is covered in test_evidence_stream.py.
        if operation == "activate":
            args = ("--transport", "pages-v1", *args)
        result = subprocess.run([sys.executable, "-X", "utf8", "-B", str(RUNNER), "evidence", operation,
                                  "--project", str(self.project), *args], cwd=self.project, env=env or self.env,
                                 capture_output=True, text=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, expected, result.stderr or result.stdout)
        self.last_evidence_stdout = result.stdout
        return json.loads(result.stderr if expected == 2 else result.stdout)

    def activate(self, *args):
        result = self.invoke("activate", "--artifact", "report.md", *args)
        for reader in ("readback", "sources"):
            self.assert_reader_call_source(result[reader + "_functions_exec_source"], result[reader + "_command"])
        return result

    def assert_reader_call_source(self, source, command):
        if command is None:
            self.assertIsNone(source)
            return
        lines = source.splitlines()
        self.assertEqual(len(lines), 4)
        self.assertEqual(lines[0], '// @exec: {"max_output_tokens": 16384}')
        prefix, suffix = "const { output, ...metadata } = await tools.exec_command(", ");"
        self.assertTrue(lines[1].startswith(prefix) and lines[1].endswith(suffix))
        arguments = json.loads(lines[1][len(prefix):-len(suffix)])
        self.assertEqual(arguments, {"cmd": command, "max_output_tokens": 16384})
        self.assertEqual(lines[2:], ["text(metadata);", "text(output);"])

    def hook(self, phase, call, request, response=None, name="webrun", **overrides):
        event = {"hook_event_name": phase, "tool_name": name, "tool_use_id": call,
                 "session_id": self.session, "cwd": str(self.project), "tool_input": request,
                 "transcript_path": "/private/never-open-this-session.jsonl"}
        if phase == "PostToolUse":
            event["tool_response"] = response
        event.update(overrides)
        result = subprocess.run([sys.executable, "-X", "utf8", "-B", str(RUNNER), "evidence", "hook"],
                                input=json.dumps(event), cwd=self.project, env=self.env,
                                capture_output=True, text=True, encoding="utf-8", timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout) if result.stdout else {}

    def directory(self):
        return self.project / ".research/evidence" / self.session

    def inventory(self):
        directory = self.directory()
        # Mutable, sanitized diagnostics are not evidence receipts. Failures must
        # still preserve every original receipt byte and grant no proof credit.
        return {path.name: path.read_bytes() for path in directory.iterdir()
                if not path.name.startswith("diagnostics-")} if directory.exists() else {}

    def native_page(self, literal, call, *, match=True):
        request = {"command": literal}
        self.assertEqual(self.hook("PreToolUse", call, request, name="Bash"), {})
        shell = (["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", literal]
                 if os.name == "nt" else ["sh", "-c", literal])
        result = subprocess.run(shell, cwd=self.project, env=self.env, capture_output=True,
                                text=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        value = json.loads(result.stdout)
        self.assertEqual(value["status"], "emitted")
        if "next_functions_exec_source" in value:
            self.assert_reader_call_source(value["next_functions_exec_source"], value["next_command"])
        if match:
            self.assertEqual(self.hook("PostToolUse", call, request, result.stdout, name="Bash"), {})
        return value, result.stdout

    def native_readback(self, activation, call, *, sources=False):
        literal = activation["sources_command" if sources else "readback_command"]
        frames = []
        while literal:
            value, output = self.native_page(literal, call if not frames else call + "-" + str(len(frames)))
            frames.append(value)
            self.assertLessEqual(len(output.encode("utf-8")), 16384)
            literal = value["next_command"]
        self.assertEqual([frame["page"]["index"] for frame in frames], list(range(len(frames))))
        return {"status": "emitted", "receipt_id": frames[0]["receipt_id"],
                "readback": json.loads("".join(frame["page"]["text"] for frame in frames))}

    def test_inactive_and_root_only_activation_do_not_create_unrelated_state(self):
        request = {"search_query": [{"q": "public evidence"}], "response_length": "short"}
        self.assertEqual(self.invoke("check")["status"], "not_activated")
        self.assertEqual(self.invoke("sources")["status"], "not_activated")
        self.assertEqual(self.hook("PostToolUse", "inactive", request, "public result"), {})
        self.assertFalse((self.project / ".research").exists())
        bad_env = dict(self.env, CODEX_THREAD_ID="22222222-2222-4222-8222-222222222222")
        self.invoke("activate", "--artifact", "report.md", expected=2, env=bad_env)
        self.invoke("activate", "--artifact", "report.md", expected=2,
                    env=dict(self.env, CODEX_SESSION_ID=""))
        for path in ("../outside.txt", ".git/config", ".codex/config.toml", ".research/evidence/receipt.json"):
            self.invoke("activate", "--artifact", path, expected=2)
        self.assertFalse((self.project / ".research").exists())
        self.invoke("activate", "--artifact", "report.md", "--experiment", expected=2)
        self.assertFalse((self.project / ".git").exists())
        activation = self.activate("--public-web", "--record", "report.md")
        original = self.inventory()
        for extra in ({"agent_id": None}, {"agent_type": "worker"}, {"cwd": str(self.project.parent)},
                      {"session_id": "22222222-2222-4222-8222-222222222222"}):
            self.assertEqual(self.hook("PreToolUse", "wrong-owner", request, **extra), {})
        self.assertEqual(self.inventory(), original)
        self.assertEqual(self.activate("--public-web", "--record", "report.md")["generation"], activation["generation"])
        self.invoke("activate", "--artifact", "different.md", expected=2)
        self.assertFalse((self.project / ".research/protocol.json").exists())

    @unittest.skipUnless(os.name == "nt", "Short-name aliases and junctions are Windows root boundaries")
    def test_windows_short_alias_keeps_canonical_identity_and_rejects_junction(self):
        import ctypes
        from ctypes import wintypes
        import shutil
        import stat

        powershell = shutil.which("powershell.exe")
        if powershell is None:
            self.skipTest("Windows junction construction unavailable: powershell.exe not installed")
        original = self.project.resolve()
        short_name = ctypes.WinDLL("kernel32", use_last_error=True).GetShortPathNameW
        short_name.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        short_name.restype = wintypes.DWORD
        size = short_name(str(original), None, 0)
        self.assertGreater(size, 0, ctypes.get_last_error())
        buffer = ctypes.create_unicode_buffer(size)
        written = short_name(str(original), buffer, size)
        self.assertTrue(0 < written < size, ctypes.get_last_error())
        alias = Path(buffer.value)
        if alias == original:
            self.skipTest("Windows filesystem did not expose a distinct 8.3 alias")
        self.assertEqual(alias.resolve(), original)
        self.assertTrue(alias.samefile(original))
        for component in (*reversed(alias.parents), alias):
            metadata = component.lstat()
            self.assertFalse(stat.S_ISLNK(metadata.st_mode))
            self.assertFalse(metadata.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)

        self.project = alias
        self.assertEqual(self.invoke("check")["status"], "not_activated")
        self.assertFalse((original / ".research").exists())
        activation = self.activate()
        self.assertIn("'" + str(original).replace("'", "''") + "'", activation["readback_command"])
        session = json.loads((self.directory() / "session.json").read_text(encoding="utf-8"))
        self.assertEqual(session["value"]["project"], str(original))
        self.native_readback(activation, "alias-reader")
        self.assertTrue(self.invoke("check")["ready_to_close"])

        owned = Path(self.temporary.name).resolve()
        junction = owned / "linked root"
        self.assertTrue(original.is_relative_to(owned))
        self.assertTrue(junction.absolute().is_relative_to(owned))
        self.assertFalse(junction.exists())
        before = {path.relative_to(original): path.read_bytes() for path in original.rglob("*") if path.is_file()}
        try:
            result = subprocess.run(
                [powershell, "-NoProfile", "-NonInteractive", "-Command",
                 "$ErrorActionPreference = 'Stop'; New-Item -ItemType Junction -Path $env:RESEARCH_TEST_LINK -Target $env:RESEARCH_TEST_TARGET | Out-Null"],
                env=dict(self.env, RESEARCH_TEST_LINK=str(junction), RESEARCH_TEST_TARGET=str(original)),
                capture_output=True, text=True, encoding="utf-8", timeout=60,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(junction.resolve(), original)
            self.project = junction
            for operation, args in (("check", ()), ("activate", ("--artifact", "report.md"))):
                self.assertRegex(self.invoke(operation, *args, expected=2)["error"], "link|junction|reparse")
            self.project = original
            request = {"command": activation["readback_command"]}
            self.assertEqual(self.hook("PreToolUse", "linked-cwd", request, name="Bash", cwd=str(junction)), {})
            self.assertEqual({path.relative_to(original): path.read_bytes() for path in original.rglob("*") if path.is_file()}, before)
        finally:
            self.project = original
            if junction.exists():
                self.assertEqual(junction.resolve(), original)
                os.rmdir(junction)  # Remove only the owned junction, never its target.
        self.assertEqual({path.relative_to(original): path.read_bytes() for path in original.rglob("*") if path.is_file()}, before)

    def test_saved_readback_requires_native_match_and_becomes_stale_after_correction(self):
        activation = self.activate()
        emitted = self.invoke("readback")
        self.assertIn("Source/access table", json.loads(emitted["page"]["text"])["snapshot"]["artifacts"][0]["text"])
        status = self.invoke("check")
        self.assertTrue(status["fresh"])
        self.assertFalse(status["native_response_matched"])
        self.assertEqual(status["unmet"], ["latest_native_reader_match"])
        self.assertEqual(status["latest_readback"], emitted["receipt_id"])
        self.assertEqual(status["readback_command"], activation["readback_command"])
        self.assert_reader_call_source(status["next_readback_functions_exec_source"], status["next_readback_command"])
        self.assertIn("No native response match", status["reader_recovery"])
        self.assertIn("not a normal-close prerequisite", status["semantic_review_note"])
        before = self.inventory()
        refused = self.invoke("close", expected=2)
        self.assertEqual(refused["evidence"], status)
        self.assertEqual(self.inventory(), before)
        request = {"command": activation["readback_command"]}
        self.hook("PreToolUse", "wrong-response-shape", request, name="Bash")
        before_failure = self.inventory()
        rejected = self.hook("PostToolUse", "wrong-response-shape", request,
                             {"stdout": json.dumps(emitted)}, name="Bash")
        self.assertEqual(rejected["decision"], "block")
        self.assertIn("[stage=reader_response_type]", rejected["reason"])
        self.assertNotIn("Source/access table", json.dumps(rejected))
        self.assertEqual(self.inventory(), before_failure)
        self.hook("PreToolUse", "malformed-reader-json", request, name="Bash")
        before_failure = self.inventory()
        rejected = self.hook("PostToolUse", "malformed-reader-json", request,
                             '{"private":"reader-secret', name="Bash")
        self.assertEqual(rejected["decision"], "block")
        self.assertIn("[stage=reader_response_json]", rejected["reason"])
        self.assertNotIn("reader-secret", json.dumps(rejected))
        self.assertEqual(self.inventory(), before_failure)
        self.assertFalse(self.invoke("check")["native_response_matched"])
        wrong_request = {"command": activation["readback_command"] + "\n"}
        self.assertEqual(self.hook("PostToolUse", "unmatched", wrong_request, json.dumps(emitted), name="Bash"), {})
        matched = self.native_readback(activation, "reader-one")
        self.assertTrue(self.invoke("check")["ready_to_close"])
        self.assertIsNone(self.invoke("check")["next_readback_functions_exec_source"])
        old_receipt = (self.directory() / ("readback-" + matched["receipt_id"] + ".json")).read_bytes()
        self.report.write_text("Source/access table: corrected locator and actual four-attempt budget.\n", encoding="utf-8")
        self.assertEqual(self.invoke("check")["status"], "stale")
        self.invoke("close", expected=2)
        corrected = self.native_readback(activation, "reader-two")
        self.assertIn("corrected locator", corrected["readback"]["snapshot"]["artifacts"][0]["text"])
        self.assertEqual((self.directory() / ("readback-" + matched["receipt_id"] + ".json")).read_bytes(), old_receipt)
        final_bytes = self.report.read_bytes()
        self.report.unlink()
        self.assertEqual(self.invoke("check")["status"], "incomplete")
        self.invoke("close", expected=2)
        self.report.write_bytes(final_bytes)
        closed = self.invoke("close")
        self.assertEqual(closed["status"], "closed")
        self.assertFalse(closed["semantic_review_verified"])
        original = self.inventory()
        self.assertEqual(self.hook("PreToolUse", "after-close", {"find": [{"ref_id": "https://example.com/", "pattern": "text"}]}), {})
        self.assertEqual(self.inventory(), original)
        self.assertEqual(self.invoke("check")["status"], "closed")
        self.assertTrue(self.invoke("check")["current_evidence"]["ready_to_close"])
        self.assertTrue(self.invoke("close")["current_evidence"]["ready_to_close"])
        self.assertEqual(self.inventory(), original)
        self.report.write_text("Corrected again after closing.\n", encoding="utf-8")
        stale = self.invoke("check")
        self.assertEqual(stale["status"], "closed")
        self.assertEqual(stale["current_evidence"]["status"], "stale")
        self.assertFalse(stale["current_evidence"]["ready_to_close"])
        self.assertEqual(self.invoke("close", expected=2)["evidence"], stale)
        self.assertEqual(self.invoke("close", "--incomplete", "--reason", "Later content changed."), stale)
        self.invoke("close", "--incomplete", expected=2)
        self.assertEqual(self.invoke("readback")["status"], "closed")
        self.assertEqual(self.hook("PostToolUse", "closed-reader", request, "no new receipt", name="Bash"), {})
        self.report.unlink()
        missing = self.invoke("check")["current_evidence"]
        self.assertEqual(missing["status"], "incomplete")
        self.assertIn("missing", missing["issue"])
        self.invoke("close", expected=2)
        self.assertEqual(self.inventory(), original)
        self.report.write_bytes(final_bytes)
        self.assertNotEqual(self.activate()["generation"], activation["generation"])

    def test_public_capture_preserves_all_three_operations_and_native_reader(self):
        activation = self.activate("--public-web", "--record", "report.md")
        requests = [{"search_query": [{"q": f"public evidence {i}", "domains": ["docs.python.org"]}
                                       for i in range(4)], "response_length": "long"},
                    {"open": [{"ref_id": "https://docs.python.org/3/library/hashlib.html", "lineno": i}
                              for i in range(5)]},
                    {"find": [{"ref_id": "turn1view0", "pattern": f"sha256 {i}"} for i in range(9)]},
                    {"find": [{"ref_id": "turn1view0", "pattern": "counter"}],
                     "open": [{"ref_id": "https://example.com/primary-source"}], "response_length": "short"},
                    {"search_query": [{"q": "primary evidence"}],
                     "open": [{"ref_id": "turn1search0", "lineno": 10}],
                     "find": [{"ref_id": "turn1view0", "pattern": "methods"}], "response_length": "long"}]
        for index, request in enumerate(requests):
            call = "web-" + str(index)
            response = [{"type": "input_text" if index % 2 == 0 else "text", "text": f"Public source turn{index}view0: checked passage."}]
            self.assertEqual(self.hook("PreToolUse", call, request), {})
            self.assertEqual(self.hook("PostToolUse", call, request, response), {})
            original = self.inventory()
            self.assertEqual(self.hook("PostToolUse", call, request, response), {})
            self.assertEqual(self.inventory(), original)
            source = self.native_readback(activation, "source-" + str(index), sources=True)["readback"]["capture"]
            self.assertEqual(source["request"], request)
            self.assertEqual(source["returned_text"]["content"], response)
            with self.report.open("a", encoding="utf-8") as stream:
                stream.write("\n".join(ref["path"] for ref in source["receipts"]) + "\n")
        readback = self.native_readback(activation, "reader")
        self.assertEqual(len(readback["readback"]["snapshot"]["web"]["receipts"]), 2 * len(requests))
        self.assertTrue(self.invoke("check")["ready_to_close"])
        self.assertFalse((self.project / ".research/protocol.json").exists())
        self.assertFalse((self.project / ".git").exists())

    def test_public_reference_subtypes_and_pre_validation_preserve_usable_capture(self):
        activation = self.activate("--public-web", "--record", "report.md")
        before = self.inventory()
        for index, reference in enumerate(("file:///C:/Users/example/source.md", "../private.md",
                                            "C:\\Users\\example\\source.md",
                                            "https://?query-only", "https:///missing-host", "https://[broken",
                                            "https://user:secret@example.org/source", "https://@example.org/source",
                                            "https://exam\nple.org/source",
                                            "\x01https://example.org/source",
                                            "turn1X" + "9" * 120000 + "Z")):
            refused = self.hook("PreToolUse", f"invalid-{index}", {"open": [{"ref_id": reference}]})
            self.assertEqual(refused["decision"], "block")
            self.assertIn("before retrieval", refused["reason"])
            self.assertEqual(self.inventory(), before)
        # Synthetic hook envelopes exercise the real CLI, including a subtype
        # returned by the native H01 search; source IDs are never normalized.
        request = {"open": [{"ref_id": "turn0academia21"}, {"ref_id": "turn9future_source3"},
                            {"ref_id": "HTTPS://example.org/source"},
                            {"ref_id": "https://example.org?contact=editor@example.org"}],
                   "find": [{"ref_id": "turn0academia21", "pattern": "snapshot"}]}
        self.assertEqual(self.hook("PreToolUse", "valid", request), {})
        self.assertEqual(self.hook("PostToolUse", "valid", request, "Public source passage."), {})
        source = self.native_readback(activation, "source", sources=True)["readback"]["capture"]
        self.assertEqual(source["request"], request)
        self.report.write_text("\n".join(ref["path"] for ref in source["receipts"]), encoding="utf-8")
        self.native_readback(activation, "final")
        self.assertTrue(self.invoke("check")["ready_to_close"])
        self.assertFalse(self.invoke("close")["incomplete"])

    def test_private_unsupported_missing_attempt_and_conflicts_remain_incomplete(self):
        activation = self.activate("--public-web", "--record", "report.md")
        request = {"find": [{"ref_id": "https://example.com/", "pattern": "public"}]}
        self.assertEqual(self.hook("PreToolUse", "original", request), {})
        self.assertEqual(self.hook("PostToolUse", "original", request, "original public result"), {})
        source = self.native_readback(activation, "source", sources=True)["readback"]["capture"]
        self.report.write_text("\n".join(ref["path"] for ref in source["receipts"]), encoding="utf-8")
        original = {name: raw for name, raw in self.inventory().items() if name.endswith("-post.json")}
        self.assertEqual(self.hook("PostToolUse", "original", request, "conflicting public result")["decision"], "block")
        for name, raw in original.items():
            self.assertEqual((self.directory() / name).read_bytes(), raw)
        secret = "NEVER_RETAIN_PRIVATE_BODY_12345"
        for call, invalid in (("too-many-searches", {"search_query": [{"q": "public evidence"}] * 5}),
                              ("empty-find", {"find": []}),
                              ("mixed-empty-find", {"open": [{"ref_id": "https://example.com/"}], "find": []}),
                              ("mixed-invalid-member", {"open": [{"ref_id": "https://example.com/", "lineno": True}],
                                                        "find": [{"ref_id": "turn1view0", "pattern": "text"}]}),
                              ("mixed-unsupported", {"open": [{"ref_id": "https://example.com/"}],
                                                     "click": [{"ref_id": "turn1view0", "id": 1}]}),
                              ("mixed-private", {"open": [{"ref_id": "https://example.com/"}],
                                                 "find": [{"ref_id": "turn1view0", "pattern": json.dumps({"private_context": secret})}]}),
                              ("oversized-find", {"find": [{"ref_id": "turn1view0", "pattern": "x" * 262144}]})):
            self.assertEqual(self.hook("PreToolUse", call, invalid)["decision"], "block")
        for call, response in (("private", [{"type": "input_text", "text": json.dumps({"encrypted_content": secret})}]),
                               ("extra-key", [{"type": "input_text", "text": secret, "extra": True}])):
            self.hook("PreToolUse", call, request)
            self.assertEqual(self.hook("PostToolUse", call, request, response)["decision"], "block")
        self.assertEqual(self.hook("PostToolUse", "missing-pre", request, "public result")["decision"], "block")
        all_receipts = b"\n".join(self.inventory().values())
        self.assertNotIn(secret.encode(), all_receipts)
        self.assertNotIn(b"never-open-this-session", all_receipts)
        self.assertNotIn(b"conflicting public result", all_receipts)
        self.native_readback(activation, "reader")
        self.assertFalse(self.invoke("check")["web"]["complete"])
        self.invoke("close", expected=2)
        self.invoke("close", "--incomplete", expected=2)
        closed = self.invoke("close", "--incomplete", "--reason", "Capture remains incomplete; no retrieval retry.")
        self.assertTrue(closed["incomplete"])

    def test_source_prerequisite_defers_then_recovers_with_native_read_and_retained_refs(self):
        self.invoke("activate", "--artifact", "report.md", "--public-web", expected=2)
        self.invoke("activate", "--artifact", "report.md", "--public-web", "--record", "other.md", expected=2)
        self.assertFalse((self.project / ".research").exists())
        self.report.unlink()
        activation = self.activate("--artifact", "checkpoint.md", "--public-web", "--record", "report.md")
        self.assertEqual(activation["reader_output_hint"], self.invoke("check")["reader_output_hint"])
        self.assertIn("16384", activation["reader_output_hint"])
        self.assertIn("bytes are not tokens", activation["reader_output_hint"])
        self.assertIn("delivery is not verified", activation["reader_output_hint"])
        saved_activation = json.loads((self.directory() / "session.json").read_text(encoding="utf-8"))["value"]["activations"][-1]
        self.assertNotIn("reader_output_hint", saved_activation)
        request = {"open": [{"ref_id": "https://example.com/source"}, {"ref_id": "turn1search0"}]}
        response = [{"type": "text", "text": "First complete source return."},
                    {"type": "input_text", "text": "Second source: metadata only, version 3.7."}]
        self.assertEqual(self.hook("PreToolUse", "first", request), {})
        self.assertEqual(self.hook("PostToolUse", "first", request, response), {})
        before = self.inventory()
        deferred = self.hook("PreToolUse", "next", request)
        self.assertEqual(deferred["decision"], "block")
        self.assertIn("deferred before retrieval", deferred["reason"])
        self.assertEqual(self.inventory(), before)
        emitted = self.invoke("sources")
        emitted_bundle = json.loads(emitted["page"]["text"])
        capture = emitted_bundle["capture"]
        self.assertEqual(set(emitted), {"status", "reader", "receipt_id", "generation", "page", "next_command",
                                        "next_functions_exec_source"})
        self.assertEqual(set(capture), {"id", "request", "captured_at", "receipts", "returned_text"})
        self.assertEqual(emitted_bundle["record_reference"], "source:" + capture["id"])
        self.assertEqual(capture["request"], request)
        self.assertEqual(capture["returned_text"]["content"], response)
        self.assertTrue(capture["captured_at"])
        self.assertEqual(emitted_bundle["remaining_unread_captures"], 0)
        self.assertEqual(emitted_bundle["record"], "report.md")
        self.assertEqual(emitted_bundle["missing_record_refs"], [ref["path"] for ref in capture["receipts"]])
        self.assertIn("when this bundle was created", emitted_bundle["record_refs_hint"])
        self.assertIn("not a source access or capture failure", emitted_bundle["record_refs_hint"])
        self.assertFalse(self.report.exists())
        self.assertFalse((self.project / "checkpoint.md").exists())
        references = "\n".join(ref["path"] for ref in capture["receipts"]) + "\n"
        for ref in capture["receipts"]:
            self.assertEqual(hashlib.sha256((self.project / ref["path"]).read_bytes()).hexdigest(), ref["sha256"])
        self.report.write_text(emitted_bundle["record_reference"], encoding="utf-8")
        self.assertEqual(self.hook("PreToolUse", "next", request)["decision"], "block")
        status = self.invoke("check")["sources"]
        self.assertTrue(status["pending_reads"])
        self.assertEqual(status["missing_record_refs"], [])
        # Exact command and emitted JSON are both necessary, even with real saved references.
        reader = {"command": activation["sources_command"]}
        self.hook("PreToolUse", "wrong-source", reader, name="Bash")
        altered = {**emitted, "receipt_id": "0" * 64}
        self.assertEqual(self.hook("PostToolUse", "wrong-source", reader, json.dumps(altered), name="Bash")["decision"], "block")
        self.report.write_text("Working assessment pending.\n", encoding="utf-8")
        self.native_readback(activation, "matched-source", sources=True)
        status = self.invoke("check")["sources"]
        self.assertEqual(status["pending_reads"], [])
        self.assertEqual(len(status["missing_record_refs"]), 2)
        self.assertEqual(self.hook("PreToolUse", "next", request)["decision"], "block")
        self.assertIn("receipt paths", self.invoke("close", expected=2)["error"])
        self.report.write_text(references, encoding="utf-8")
        (self.project / "checkpoint.md").write_text("Pending semantic assessment remains explicit.\n", encoding="utf-8")
        self.native_readback(activation, "final-one")
        self.assertTrue(self.invoke("check")["ready_to_close"])
        empty = self.native_readback(activation, "no-pending-source", sources=True)
        self.assertIsNone(empty["readback"]["capture"])
        self.assertIsNone(empty["readback"]["record_reference"])
        self.assertEqual(empty["readback"]["missing_record_refs"], [])
        self.assertEqual(emitted_bundle["missing_record_refs"], [ref["path"] for ref in capture["receipts"]])
        self.assertTrue(self.invoke("check")["fresh"])  # Generated packet/match records do not self-invalidate.
        self.report.write_text(capture["receipts"][0]["path"], encoding="utf-8")
        before = self.inventory()
        self.assertEqual(self.hook("PreToolUse", "next", request)["decision"], "block")
        self.assertEqual(self.inventory(), before)
        self.invoke("close", expected=2)
        self.report.write_text(references, encoding="utf-8")
        self.assertTrue(self.invoke("check")["ready_to_close"])
        # The original deferred operation may now proceed; its new capture stales the final reader.
        self.assertEqual(self.hook("PreToolUse", "next", request), {})
        self.assertEqual(self.hook("PostToolUse", "next", request, "Later complete source."), {})
        self.assertFalse(self.invoke("check")["fresh"])
        self.invoke("close", expected=2)
        later = self.native_readback(activation, "later-source", sources=True)["readback"]["capture"]
        self.report.write_text(references + "\n".join(ref["path"] for ref in later["receipts"]), encoding="utf-8")
        self.native_readback(activation, "final-two")
        self.assertFalse(self.invoke("close")["semantic_review_verified"])
        # Original activation shape stays readable, with no fabricated source acknowledgement.
        session_path = self.directory() / "session.json"
        envelope = json.loads(session_path.read_text(encoding="utf-8"))
        old = envelope["value"]["activations"][-1]
        del old["record"], old["sources_command"]
        def save_legacy():
            raw = json.dumps(envelope["value"], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            envelope["sha256"] = hashlib.sha256(raw).hexdigest()
            session_path.write_text(json.dumps(envelope), encoding="utf-8")
        save_legacy()
        before = self.inventory()
        self.assertEqual(self.invoke("check")["status"], "closed")
        self.assertEqual(self.inventory(), before)
        old.update(state="active", closed_at=None, reason=None)
        save_legacy()
        self.assertIn("Legacy", self.invoke("close", expected=2)["error"])
        self.assertIn("Legacy", self.hook("PreToolUse", "legacy", request)["reason"])
        self.assertTrue(self.invoke("close", "--incomplete", "--reason", "Preserve the original source boundary.")["incomplete"])

    def test_source_tokens_bind_each_current_capture_and_detect_record_changes(self):
        activation = self.activate("--public-web", "--record", "report.md")
        request = {"open": [{"ref_id": "https://example.com/source"}]}
        self.assertEqual(self.hook("PreToolUse", "first", request), {})
        self.assertEqual(self.hook("PostToolUse", "first", request, "Public source."), {})
        bundle = self.native_readback(activation, "source", sources=True)["readback"]
        token = bundle["record_reference"]
        self.assertEqual(token, "source:" + bundle["capture"]["id"])
        paths = [ref["path"] for ref in bundle["capture"]["receipts"]]
        invalid = ["source:" + "0" * 64, token[:-1], token + "0", token.upper()]
        invalid += [prefix + token for prefix in ("a", "_", ":", "/", "-", "é")]
        invalid += [token + suffix for suffix in ("a", "_", ":", "/", "-", "é")]
        for text in invalid:
            with self.subTest(invalid=text):
                self.report.write_text(text, encoding="utf-8")
                status = self.invoke("check")["sources"]
                self.assertEqual(status["pending_reads"], [])
                self.assertEqual(status["missing_record_refs"], paths)
                self.assertFalse(status["ready"])
        for left, right in (("", ""), ("\n", "\t"), ("`", "`"), ('"', '"'), ("'", "'"),
                            ("(", ")"), ("[", "]"), ("{", "}"), (" ", ","),
                            (" ", ";"), (" ", "."), (" ", "!"), (" ", "?")):
            with self.subTest(delimiters=(left, right)):
                self.report.write_text(left + token + right, encoding="utf-8")
                self.assertTrue(self.invoke("check")["sources"]["ready"])
        self.native_readback(activation, "first-final")
        self.assertTrue(self.invoke("close")["ready_to_close"])

        current = self.activate("--public-web", "--record", "report.md")
        self.assertNotEqual(current["generation"], activation["generation"])
        self.assertEqual(self.hook("PreToolUse", "current", request), {})
        self.assertEqual(self.hook("PostToolUse", "current", request, "Current public source."), {})
        current_bundle = self.native_readback(current, "current-source", sources=True)["readback"]
        current_token = current_bundle["record_reference"]
        current_paths = [ref["path"] for ref in current_bundle["capture"]["receipts"]]
        self.report.write_text(token, encoding="utf-8")
        self.assertNotEqual(token, current_token)
        self.assertEqual(self.invoke("check")["sources"]["missing_record_refs"], current_paths)
        self.report.write_text(current_token, encoding="utf-8")
        self.assertEqual(self.hook("PreToolUse", "later", request), {})
        self.assertEqual(self.hook("PostToolUse", "later", request, "Another current source."), {})
        later = self.native_readback(current, "later-source", sources=True)["readback"]
        self.report.write_text(later["record_reference"], encoding="utf-8")
        self.assertEqual(self.invoke("check")["sources"]["missing_record_refs"], current_paths)
        complete = "\n".join((token, current_token, later["record_reference"]))
        self.report.write_text(complete, encoding="utf-8")
        self.native_readback(current, "complete-final")
        self.assertTrue(self.invoke("check")["ready_to_close"])
        self.report.write_text(token + "\n" + later["record_reference"], encoding="utf-8")
        status = self.invoke("check")
        self.assertFalse(status["fresh"])
        self.assertTrue(status["native_response_matched"])
        self.assertEqual(status["sources"]["pending_reads"], [])
        self.assertEqual(status["sources"]["missing_record_refs"], current_paths)
        self.assertFalse(self.invoke("close", expected=2)["evidence"]["ready_to_close"])
        self.report.write_text(complete, encoding="utf-8")
        self.assertTrue(self.invoke("close")["ready_to_close"])

    def test_paged_reader_preserves_unicode_and_requires_every_unique_native_page(self):
        text = ('quote " slash \\ CRLF\r\n café e\u0301 漢字 😀\n' * 1300)
        self.report.write_bytes(text.encode("utf-8"))
        activation = self.activate()
        first, output = self.native_page(activation["readback_command"], "page-zero")
        self.assertLessEqual(len(output.encode("utf-8")), 16384)
        receipt = first["receipt_id"]
        count = first["page"]["count"]
        self.assertGreater(count, 2)
        self.assertFalse(self.invoke("check")["native_response_matched"])
        self.invoke("close", expected=2)
        original = self.inventory()
        # Duplicate native delivery is idempotent; a distinct reread adds no coverage.
        request = {"command": activation["readback_command"]}
        self.assertEqual(self.hook("PostToolUse", "page-zero", request, output, name="Bash"), {})
        self.assertEqual(self.inventory(), original)
        zero_command = activation["readback_command"] + f" --receipt {receipt} --page 0"
        self.native_page(zero_command, "page-zero-reread")
        self.assertEqual(self.invoke("check")["reader_progress"]["matched_pages"], 1)
        frames = {0: first}
        # Native delivery order is not a coverage requirement.
        for index in reversed(range(1, count)):
            literal = activation["readback_command"] + f" --receipt {receipt} --page {index}"
            frame, output = self.native_page(literal, "page-" + str(index))
            self.assertLessEqual(len(output.encode("utf-8")), 16384)
            frames[index] = frame
            if index != 1:
                self.assertFalse(self.invoke("check")["native_response_matched"])
        raw = b"".join(frames[index]["page"]["text"].encode("utf-8") for index in range(count))
        saved = json.loads((self.directory() / ("readback-" + receipt + ".json")).read_text(encoding="utf-8"))["value"]
        expected = json.dumps(saved, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.assertEqual(raw, expected)
        self.assertEqual(hashlib.sha256(raw).hexdigest(), receipt)
        self.assertEqual(json.loads(raw)["snapshot"]["artifacts"][0]["text"], text)
        offset = 0
        for index in range(count):
            self.assertEqual(frames[index]["page"]["offset"], offset)
            self.assertEqual(frames[index]["page"]["count"], count)
            self.assertEqual(frames[index]["page"]["total_bytes"], len(raw))
            offset += len(frames[index]["page"]["text"].encode("utf-8"))
        self.assertTrue(self.invoke("check")["ready_to_close"])
        aggregate_path = self.directory() / ("matched-" + receipt + ".json")
        original_aggregate = aggregate_path.read_bytes()
        envelope = json.loads(original_aggregate)
        envelope["value"]["pages"].append(envelope["value"]["pages"][0])
        envelope["sha256"] = hashlib.sha256(json.dumps(envelope["value"], sort_keys=True, separators=(",", ":"),
                                                      ensure_ascii=False).encode("utf-8")).hexdigest()
        aggregate_path.write_text(json.dumps(envelope), encoding="utf-8")
        self.assertFalse(self.invoke("check")["native_response_matched"])
        aggregate_path.write_bytes(original_aggregate)
        self.assertTrue(self.invoke("close")["ready_to_close"])

    def test_reader_pages_reject_corruption_and_mutation_without_false_coverage(self):
        self.report.write_text("A complete public report.\n" * 900, encoding="utf-8")
        activation = self.activate()
        first, output = self.native_page(activation["readback_command"], "unmatched-zero", match=False)
        altered = json.loads(output)
        altered["page"]["text"] += "wrong"
        wrong_receipt = json.loads(output)
        wrong_receipt["receipt_id"] = "0" * 64
        wrong_index = json.loads(output)
        wrong_index["page"]["index"] = 1
        wrong_template = json.loads(output)
        wrong_template["next_functions_exec_source"] += "\ntext('extra output');"
        for index, bad in enumerate(("Warning: truncated output\n" + output, output[:100],
                                     {"stdout": output}, json.dumps(altered), json.dumps(wrong_receipt),
                                     json.dumps(wrong_index), json.dumps(wrong_template),
                                     output.replace('"status":', '"status":"emitted","status":', 1))):
            call = "bad-page-" + str(index)
            request = {"command": activation["readback_command"]}
            self.hook("PreToolUse", call, request, name="Bash")
            before = self.inventory()
            rejected = self.hook("PostToolUse", call, request, bad, name="Bash")
            self.assertEqual(rejected["decision"], "block")
            self.assertNotIn("A complete public report", json.dumps(rejected))
            self.assertEqual(self.inventory(), before)
            self.assertFalse(self.invoke("check")["native_response_matched"])
        literal = activation["readback_command"] + f" --receipt {first['receipt_id']} --page 0"
        first, _ = self.native_page(literal, "good-zero")
        request = {"command": first["next_command"]}
        self.hook("PreToolUse", "changed-during-page", request, name="Bash")
        page = self.invoke("readback", "--receipt", first["receipt_id"], "--page", "1")
        self.report.write_text("Corrected material after page emission.\n", encoding="utf-8")
        rejected = self.hook("PostToolUse", "changed-during-page", request,
                             json.dumps(page, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n", name="Bash")
        self.assertEqual(rejected["decision"], "block")
        self.assertIn("reader_current_evidence", rejected["reason"])
        self.assertEqual(self.invoke("check")["status"], "stale")
        self.invoke("readback", "--receipt", first["receipt_id"], "--page", "1", expected=2)
        self.invoke("close", expected=2)
        self.native_readback(activation, "corrected")
        self.assertTrue(self.invoke("close")["ready_to_close"])

    def test_multipage_source_defers_acknowledgement_and_rechecks_capture(self):
        activation = self.activate("--public-web", "--record", "report.md")
        request = {"open": [{"ref_id": "https://example.com/complete-source"}]}
        source_text = 'Public source "quoted" 😀\r\n' * 700
        self.hook("PreToolUse", "source", request)
        self.assertEqual(self.hook("PostToolUse", "source", request, source_text), {})
        first, _ = self.native_page(activation["sources_command"], "source-page-zero")
        self.assertGreater(first["page"]["count"], 1)
        saved = json.loads((self.directory() / f"sources-{first['receipt_id']}.json").read_text(encoding="utf-8"))["value"]
        self.report.write_text(saved["record_reference"], encoding="utf-8")
        self.assertEqual(self.hook("PreToolUse", "next-web", request)["decision"], "block")
        status = self.invoke("check")["sources"]
        self.assertEqual(status["missing_record_refs"], [])
        self.assertTrue(status["pending_reads"])
        self.invoke("close", expected=2)
        self.assertEqual(status["reader_progress"]["matched_pages"], 1)
        self.assertEqual(status["next_command"], first["next_command"])
        self.assert_reader_call_source(status["next_functions_exec_source"], first["next_command"])
        self.assertEqual(status["next_functions_exec_source"], first["next_functions_exec_source"])
        source_post = next(self.directory().glob("web-*-post.json"))
        original = source_post.read_bytes()
        changed = json.loads(original)
        changed["value"]["returned_text"]["text"] = "Changed public source after its first page."
        changed["sha256"] = hashlib.sha256(json.dumps(changed["value"], sort_keys=True, separators=(",", ":"),
                                                    ensure_ascii=False).encode("utf-8")).hexdigest()
        source_post.write_text(json.dumps(changed), encoding="utf-8")
        self.invoke("sources", "--receipt", first["receipt_id"], "--page", "1", expected=2)
        source_post.write_bytes(original)
        frames, literal = [first], first["next_command"]
        while literal:
            page, _ = self.native_page(literal, "source-page-" + str(len(frames)))
            frames.append(page)
            literal = page["next_command"]
        bundle = json.loads("".join(frame["page"]["text"] for frame in frames))
        self.assertEqual(bundle["capture"]["returned_text"]["text"], source_text)
        self.assertEqual(self.invoke("check")["sources"]["pending_reads"], [])
        self.report.write_text("Source assessment without its reference.\n", encoding="utf-8")
        self.assertEqual(self.hook("PreToolUse", "no-refs", request)["decision"], "block")
        self.report.write_text("\n".join(ref["path"] for ref in bundle["capture"]["receipts"]), encoding="utf-8")
        self.native_readback(activation, "final-source-report")
        self.assertTrue(self.invoke("close")["ready_to_close"])

    def test_reader_packing_reduces_generic_ordinary_text_calls_without_changing_content(self):
        ordinary = "Independent observations and complete supporting details remain in this report.\n" * 900
        self.report.write_bytes(ordinary.encode("utf-8"))
        activation = self.activate()
        first, output = self.native_page(activation["readback_command"], "packed-zero")
        fixed_count = (first["page"]["total_bytes"] + 6143) // 6144  # This fixture is entirely ASCII.
        self.assertLess(first["page"]["count"], fixed_count)
        frames = [first]
        wire_sizes = [len(output.encode("utf-8"))]
        self.assertLessEqual(len(output.encode("utf-8")), 16384)
        while frames[-1]["next_command"]:
            frame, output = self.native_page(frames[-1]["next_command"], "packed-" + str(len(frames)))
            self.assertLessEqual(len(output.encode("utf-8")), 16384)
            frames.append(frame)
            wire_sizes.append(len(output.encode("utf-8")))
        for frame in frames[:-1]:
            self.assertGreaterEqual(len(frame["page"]["text"].encode("utf-8")), 6144)
        restored = json.loads("".join(frame["page"]["text"] for frame in frames))
        self.assertEqual(restored["snapshot"]["artifacts"][0]["text"], ordinary)
        self.reader_packing_metrics = {"scenario": "generic_ordinary_ascii", "canonical_bytes": first["page"]["total_bytes"],
                                       "fixed_pages": fixed_count, "actual_pages": len(frames), "max_frame_bytes": max(wire_sizes)}
        self.assertTrue(self.invoke("close")["ready_to_close"])

    def test_reader_post_reuses_frames_without_skipping_receipt_or_freshness_reads(self):
        import importlib.util
        import io
        from unittest import mock

        text = 'Bounded "quoted" evidence, slash \\ and Unicode café 😀.\n' * 900
        self.report.write_bytes(text.encode("utf-8"))
        activation = self.activate()
        spec = importlib.util.spec_from_file_location("reader_reuse_test", RUNNER)
        reader = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reader)
        literal, frames, counts = activation["readback_command"], [], []
        while literal:
            call = "reuse-page-" + str(len(frames))
            frame, output = self.native_page(literal, call, match=False)
            event = {"hook_event_name": "PostToolUse", "tool_name": "Bash",
                     "tool_use_id": call, "session_id": self.session, "cwd": str(self.project),
                     "tool_input": {"command": literal}, "tool_response": output}
            stdin = io.TextIOWrapper(io.BytesIO(json.dumps(event).encode("utf-8")), encoding="utf-8")
            with stdin, mock.patch.object(reader.sys, "stdin", stdin), \
                    mock.patch.object(reader.os, "getcwd", return_value=str(self.project)), \
                    mock.patch.object(reader, "evidence_reader_pages", wraps=reader.evidence_reader_pages) as pages, \
                    mock.patch.object(reader, "evidence_reader_bundle", wraps=reader.evidence_reader_bundle) as bundles, \
                    mock.patch.object(reader, "evidence_reader_current", wraps=reader.evidence_reader_current) as current:
                self.assertEqual(reader.evidence_hook(), {})
            counts.append(pages.call_count)
            expected_reads = 1 if not frames else 2
            self.assertEqual(bundles.call_count, expected_reads)
            self.assertEqual(current.call_count, expected_reads)
            frames.append(frame)
            literal = frame["next_command"]
        self.assertGreater(len(frames), 1)
        bundle = json.loads("".join(frame["page"]["text"] for frame in frames))
        self.assertEqual(bundle["snapshot"]["artifacts"][0]["text"], text)
        self.assertTrue(self.invoke("check")["ready_to_close"])
        self.reader_reuse_metrics = {"scenario": "quoted_unicode_readback", "pages": len(frames),
                                     "post_frame_builds": counts,
                                     "canonical_bytes": frames[0]["page"]["total_bytes"]}
        self.assertEqual(counts, [1] * len(frames))

    def test_reader_packing_reserves_long_metadata_and_rejects_smaller_than_slice_floor(self):
        heavy = ('\\"\r\n\t e\u0301 漢字 😀 ' * 1500)
        self.report.write_bytes(heavy.encode("utf-8"))
        activation = self.activate()
        session_path = self.directory() / "session.json"
        session = json.loads(session_path.read_text(encoding="utf-8"))["value"]
        original_command = session["activations"][-1]["readback_command"]

        def save_command(padding):
            # Synthetic command metadata for sizing only; never executed or native-matched.
            session["activations"][-1]["readback_command"] = original_command + " --sizing-only=" + padding
            digest = hashlib.sha256(json.dumps(session, sort_keys=True, separators=(",", ":"),
                                               ensure_ascii=False).encode("utf-8")).hexdigest()
            session_path.write_text(json.dumps({"value": session, "sha256": digest,
                                                "recorded_at": "2026-01-01T00:00:00Z"}), encoding="utf-8")

        save_command('quoted"\\😀' * 100)
        first = self.invoke("readback")
        frames = [first]
        wire_sizes = [len(self.last_evidence_stdout.encode("utf-8"))]
        self.assertLessEqual(len(self.last_evidence_stdout.encode("utf-8")), 16384)
        for index in range(1, first["page"]["count"]):
            frame = self.invoke("readback", "--receipt", first["receipt_id"], "--page", str(index))
            self.assertLessEqual(len(self.last_evidence_stdout.encode("utf-8")), 16384)
            frames.append(frame)
            wire_sizes.append(len(self.last_evidence_stdout.encode("utf-8")))
        self.assertLessEqual(len(frames), 43)
        for frame in frames[:-1]:
            self.assertGreaterEqual(len(frame["page"]["text"].encode("utf-8")), 6141)
        restored = json.loads("".join(frame["page"]["text"] for frame in frames))
        self.assertEqual(restored["snapshot"]["artifacts"][0]["text"], heavy)
        repeated = self.invoke("readback", "--receipt", first["receipt_id"], "--page", "0")
        self.assertEqual(repeated, first)
        self.reader_packing_metrics = {"scenario": "escaped_unicode_long_metadata", "canonical_bytes": first["page"]["total_bytes"],
                                       "actual_pages": len(frames), "max_frame_bytes": max(wire_sizes)}
        self.assertFalse(self.invoke("check")["native_response_matched"])
        # Leave less than a supported slice, even for one-byte text: do not expand into tiny pages.
        session = json.loads(session_path.read_text(encoding="utf-8"))["value"]
        save_command("x" * 12000)
        before = self.inventory()
        rejected = self.invoke("readback", expected=2)
        self.assertIn("slice floor", rejected["error"])
        self.assertEqual(self.inventory(), before)
        self.assertEqual(self.last_evidence_stdout, "")

    def test_reader_call_source_preserves_quoted_commands_without_javascript_interpolation(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("reader_call_test", RUNNER)
        reader = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reader)
        for command in ("& 'C:\\project café''s files\\reader.py' --value '$() ` ${name}'",
                        "'/tmp/café'\"'\"'s files/reader.py' --value '\" \\ $() ` ${name}'\n\u2028\u2029"):
            self.assert_reader_call_source(reader.evidence_reader_call_source(command), command)

    def test_previous_paged_generation_preserves_original_frames_and_native_matches(self):
        self.report.write_text("Historical paged evidence.\n" * 900, encoding="utf-8")
        activation = self.activate()
        session_path = self.directory() / "session.json"
        envelope = json.loads(session_path.read_text(encoding="utf-8"))
        del envelope["value"]["activations"][-1]["reader_call_template"]
        envelope["sha256"] = hashlib.sha256(json.dumps(envelope["value"], sort_keys=True, separators=(",", ":"),
                                                      ensure_ascii=False).encode("utf-8")).hexdigest()
        session_path.write_text(json.dumps(envelope), encoding="utf-8")
        # Synthetic prior-generation shape; native calls still use real saved pages.
        first, _ = self.native_page(activation["readback_command"], "prior-zero")
        self.assertEqual(set(first), {"status", "reader", "receipt_id", "generation", "page", "next_command"})
        self.assertGreater(first["page"]["count"], 1)
        literal = first["next_command"]
        index = 1
        while literal:
            frame, _ = self.native_page(literal, "prior-" + str(index))
            self.assertNotIn("next_functions_exec_source", frame)
            literal = frame["next_command"]
            index += 1
        before = self.inventory()
        self.assertTrue(self.invoke("check")["ready_to_close"])
        self.assertEqual(self.inventory(), before)
        self.invoke("close")

    def test_legacy_reader_match_is_preserved_without_migration_or_current_credit(self):
        activation = self.activate()
        first = self.invoke("readback")
        receipt = first["receipt_id"]
        session_path = self.directory() / "session.json"
        session = json.loads(session_path.read_text(encoding="utf-8"))["value"]
        old = session["activations"][-1]
        del old["reader_transport"], old["latest_sources"], old["reader_call_template"]
        old["handler_sha256"] = "0" * 64

        def sha(value):
            return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                             ensure_ascii=False).encode("utf-8")).hexdigest()

        def save(path, value):
            path.write_text(json.dumps({"value": value, "sha256": sha(value),
                                        "recorded_at": "2026-01-01T00:00:00Z"}), encoding="utf-8")

        # Explicitly synthetic historical shapes; no claim of historical native execution.
        save(session_path, session)
        call = sha({"generation": old["id"], "tool_use_id": "synthetic-old-reader"})
        pre = {"call": call, "phase": "PreToolUse", "status": "attempted",
               "request_sha256": sha({"command": activation["readback_command"]})}
        post = {**pre, "phase": "PostToolUse", "status": "native_response_matched",
                "response_sha256": sha("synthetic old whole response"), "receipt_id": receipt, "generation": old["id"]}
        pre_path = self.directory() / f"reader-{old['id']}-{call}-pre.json"
        post_path = self.directory() / f"reader-{old['id']}-{call}-post.json"
        match_path = self.directory() / f"matched-{receipt}.json"
        for path, value in ((pre_path, pre), (post_path, post), (match_path, post)):
            save(path, value)
        preserved = {path: path.read_bytes() for path in (pre_path, post_path, match_path,
                     self.directory() / f"readback-{receipt}.json")}
        status = self.invoke("check")
        self.assertTrue(status["native_response_matched"])
        self.assertFalse(status["fresh"])
        self.assertFalse(status["ready_to_close"])
        self.invoke("readback", expected=2)
        self.invoke("close", expected=2)
        self.assertTrue(self.invoke("close", "--incomplete", "--reason", "Preserve the old handler generation")["incomplete"])
        for path, raw in preserved.items():
            self.assertEqual(path.read_bytes(), raw)
        fresh = self.activate()
        self.assertNotEqual(fresh["generation"], old["id"])
        self.assertFalse(self.invoke("check")["native_response_matched"])

    def test_experiment_readback_retains_obligations_and_dependency_changes(self):
        self.project = make_project(Path(self.temporary.name) / "experiment")
        self.report = self.project / "report.md"
        self.report.write_text("A bounded report with a historical obligation.\n", encoding="utf-8")
        note = self.project / ".research/history.md"
        note.write_text("An inherited calibration decision remains to be assessed.\n", encoding="utf-8")
        selected = command(self.project, "reconcile", "--note", ".research/history.md")
        activation = self.activate("--experiment")
        emitted = self.native_readback(activation, "pending-reader")
        deps = emitted["readback"]["snapshot"]["dependencies"]
        self.assertEqual(deps["coverage"][0]["text"].encode("utf-8"), note.read_bytes())
        self.assertFalse(deps["ready"])
        self.invoke("close", expected=2)
        command(self.project, "reconcile", "--unit", selected["coverage"][0]["id"], "--disposition", "context",
                "--rationale", "Retain the historical decision as context for this test.")
        self.assertFalse(self.invoke("check")["fresh"])
        self.native_readback(activation, "resolved-reader")
        self.assertTrue(self.invoke("check")["ready_to_close"])
        protocol_path = self.project / ".research/protocol.json"
        protocol = json.loads(protocol_path.read_bytes())
        status_before = command(self.project, "status")["snapshot"]
        protocol["metric"]["direction"] = "maximize"
        protocol["comparability"]["paired"] = False
        protocol_path.write_text(json.dumps(protocol), encoding="utf-8")
        self.assertFalse(self.invoke("check")["fresh"])
        self.invoke("close", expected=2)
        changes = command(self.project, "status", "--since", status_before)["changes"]
        self.assertIn("active_protocol_sha256", changes["artifact_integrity"])
        updated = self.native_readback(activation, "protocol-reader")
        self.assertEqual(updated["readback"]["snapshot"]["dependencies"]["active_protocol"], protocol)
        protocol["comparability"]["paired"] = 0
        protocol_path.write_text(json.dumps(protocol), encoding="utf-8")
        self.assertFalse(self.invoke("check")["fresh"])
        self.invoke("close", expected=2)
        self.native_readback(activation, "typed-protocol-reader")
        self.invoke("close")
        closed_inventory = self.inventory()
        note.write_text("The inherited note changed after its readback.\n", encoding="utf-8")
        changed = self.invoke("check")
        self.assertEqual(changed["status"], "closed")
        self.assertFalse(changed["current_evidence"]["fresh"])
        self.assertFalse(changed["current_evidence"]["dependencies_ready"])
        self.assertEqual(self.invoke("close", expected=2)["evidence"], changed)
        self.assertEqual(self.inventory(), closed_inventory)
        self.assertFalse((self.project / ".research/launches.json").exists())

    def test_failed_preparation_invalidates_experiment_readback(self):
        self.project = make_project(Path(self.temporary.name) / "pinned-experiment")
        (self.project / "report.md").write_text("Pinned data check.\n", encoding="utf-8")
        git(self.project, "add", "report.md")
        git(self.project, "commit", "-m", "Register experiment report")
        path = self.project / ".research/protocol.json"
        protocol = json.loads(path.read_bytes())
        protocol["expected_data_sha256"] = {"data.json": "0" * 64}
        path.write_text(json.dumps(protocol), encoding="utf-8")
        activation = self.activate("--experiment")
        self.native_readback(activation, "before-prepare")
        self.assertTrue(self.invoke("check")["ready_to_close"])
        before = command(self.project, "status")["snapshot"]
        failed = subprocess.run([sys.executable, str(RUNNER), "prepare", "--project", str(self.project),
                                 "--label", "first-attempt"], capture_output=True, text=True, timeout=30, env=os.environ.copy())
        self.assertEqual(failed.returncode, 2, failed.stdout)
        self.assertIn("SHA-256 mismatch for data.json", json.loads(failed.stderr)["error"])
        receipt, = command(self.project, "reconcile")["runner"]["input_failures"]
        self.assertIn(receipt["id"], json.loads(failed.stderr)["error"])
        self.assertFalse(self.invoke("check")["fresh"])
        self.invoke("close", expected=2)
        changed = command(self.project, "status", "--since", before)["changes"]
        self.assertEqual(changed["artifact_integrity"]["input_failure_ids"], [receipt["id"]])
        refreshed = self.native_readback(activation, "after-prepare")
        deps = refreshed["readback"]["snapshot"]["dependencies"]
        self.assertEqual(deps["input_failures"], [receipt])
        self.assertEqual(deps["runs"], [])
        self.assertEqual(command(self.project, "inspect")["launch_claims_used"], 0)
        self.assertTrue(self.invoke("check")["ready_to_close"])
        self.invoke("close")

    def test_native_experiment_readers_observe_only_published_records(self):
        from contextlib import contextmanager
        from test_evidence_stream import r

        self.project = make_project(Path(self.temporary.name) / "publication")
        (self.project / "report.md").write_text("Report with an attached experiment.\n", encoding="utf-8")
        actual_lock, actual_entries = r.project_lock, r.record_entries
        protected, observations = False, []

        @contextmanager
        def observe_lock(*args, **kwargs):
            nonlocal protected
            with actual_lock(*args, **kwargs):
                protected = True
                try:
                    yield
                finally:
                    protected = False

        def read_entries(*args, **kwargs):
            observations.append(protected)
            return actual_entries(*args, **kwargs)

        with mock.patch.dict(os.environ, self.env), mock.patch.object(r, "project_lock", observe_lock), \
                mock.patch.object(r, "record_entries", side_effect=read_entries):
            activation = r.evidence_action(r.argparse.Namespace(operation="activate", project=str(self.project),
                artifact=["report.md"], public_web=False, experiment=True, record=None, transport="pages-v1"))
            reads_at_activation = observations.copy()
            self.native_readback(activation, "published")
            observations.clear()
            status = r.workflow_status(r.argparse.Namespace(project=str(self.project), since=None))
        self.assertTrue(status["native_verification"]["ready_to_close"])
        self.assertTrue(reads_at_activation and all(reads_at_activation), reads_at_activation)
        self.assertTrue(observations and all(observations), observations)


class FakeProcess:
    pid = 4321

    def __init__(self):
        self.returncode = None
        self.killed = False

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9

    def wait(self, timeout):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


class CleanupObservabilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location("cleanup_observability_runner", RUNNER)
        cls.runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.runner)

    def call(self, run_result):
        process = FakeProcess()
        behavior = ({"side_effect": run_result} if isinstance(run_result, BaseException)
                    else {"return_value": run_result})
        with mock.patch.object(self.runner.os, "name", "nt"), \
                mock.patch.object(self.runner.subprocess, "run", **behavior) as invoked:
            detail = self.runner.stop_owned_process(process)
        self.assertEqual(invoked.call_args.args[0], ["taskkill", "/PID", "4321", "/T", "/F"])
        return process, detail

    def test_success_retains_bounded_diagnostics_and_keeps_descendants_unknown(self):
        stdout = b"SUCCESS: process tree terminated\r\n" + b"x" * 5000
        process, detail = self.call(subprocess.CompletedProcess([], 0, stdout, b""))
        self.assertFalse(process.killed)
        self.assertTrue(detail["direct_child_reaped"])
        self.assertTrue(detail["signal_succeeded"])
        self.assertEqual(detail["scope"], "OS-requested process tree")
        self.assertEqual(detail["descendant_state"], "unknown")
        self.assertEqual(detail["taskkill"]["status"], "completed")
        self.assertEqual(detail["taskkill"]["returncode"], 0)
        self.assertEqual(detail["taskkill"]["stdout"]["sha256"], hashlib.sha256(stdout).hexdigest())
        self.assertEqual(detail["taskkill"]["stdout"]["total_bytes"], len(stdout))
        self.assertEqual(detail["taskkill"]["stdout"]["displayed_bytes"], 4096)
        self.assertTrue(detail["taskkill"]["stdout"]["truncated"])

    def test_failure_retains_stderr_and_keeps_descendants_unknown(self):
        stderr = b"ERROR: Access is denied.\r\n"
        process, detail = self.call(subprocess.CompletedProcess([], 5, b"", stderr))
        self.assertTrue(process.killed)
        self.assertEqual(detail["taskkill"]["returncode"], 5)
        self.assertEqual(detail["taskkill"]["stderr"]["text"], stderr.decode())
        self.assertTrue(detail["direct_child_kill_fallback"])
        self.assertTrue(detail["direct_child_reaped"])
        self.assertEqual(detail["descendant_state"], "unknown")

    def test_timeout_retains_partial_streams_and_keeps_descendants_unknown(self):
        timeout = subprocess.TimeoutExpired("taskkill", 5, output=b"partial out", stderr=b"partial err")
        process, detail = self.call(timeout)
        self.assertTrue(process.killed)
        self.assertEqual(detail["taskkill"]["status"], "timed_out")
        self.assertEqual(detail["taskkill"]["stdout"]["text"], "partial out")
        self.assertEqual(detail["taskkill"]["stderr"]["text"], "partial err")
        self.assertTrue(detail["direct_child_reaped"])
        self.assertEqual(detail["descendant_state"], "unknown")

    def test_launch_error_is_bounded_and_keeps_descendants_unknown(self):
        process, detail = self.call(OSError("taskkill unavailable"))
        self.assertTrue(process.killed)
        self.assertEqual(detail["taskkill"]["status"], "launch_error")
        self.assertEqual(detail["taskkill"]["error_type"], "OSError")
        self.assertEqual(detail["taskkill"]["error"]["text"], "taskkill unavailable")
        self.assertTrue(detail["direct_child_reaped"])
        self.assertEqual(detail["descendant_state"], "unknown")


if __name__ == "__main__":
    unittest.main()
