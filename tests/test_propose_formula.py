"""Offline workflow tests. Neither the upstream release nor the tap is real."""

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest import mock

from test_prepare_formula import COMMIT, RENDERER, ReleaseFixture, TAG_OBJECT, TEMPLATE, VERSION

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
try:
    import propose_formula as bot
finally:
    sys.path.pop(0)

BASE = hashlib.sha1(b"base").hexdigest()
HEAD = hashlib.sha1(b"new").hexdigest()


class Tap:
    def __init__(self):
        self.calls = []
        self.open, self.closed, self.pending = [], [], []
        self.branch = []
        self.main = BASE
        self.new_branch = None

    def __call__(self, path, **payload):
        self.calls.append((path, payload))
        if path.startswith("pulls?state=all"):
            return self.closed
        if path.startswith("pulls?state=open"):
            return self.open
        if path == "pulls/8/files?per_page=100":
            return self.pending
        if path.startswith("git/matching-refs/heads/"):
            return self.branch
        if path == "git/ref/heads/main":
            return {"object": {"sha": self.main}}
        if path == "git/commits/" + BASE:
            return {"tree": {"sha": BASE}}
        if path in {"git/trees", "git/commits"}:
            return {"sha": HEAD}
        if path == "git/refs":
            self.new_branch = payload["ref"]
            return {"object": {"sha": payload["sha"]}, "ref": payload["ref"]}
        if path == "pulls":
            return {"html_url": "https://example.invalid/pull/8",
                    "head": {"sha": HEAD}, "base": {"sha": BASE}}
        raise AssertionError("Unexpected request " + path)

    def writes(self):
        return [(path, data) for path, data in self.calls if data]


class ProposalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "outside"
        self.output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(mock.patch.object(socket, "create_connection", side_effect=AssertionError("network access")))
        self.fixture = ReleaseFixture()
        self.fixture.ref["object"] = {"type": "tag", "sha": TAG_OBJECT}
        self.latest = dict(self.fixture.release, target_commitish=COMMIT)
        self.api = Tap()
        self.current("1.1.9")

    def current(self, version):
        formula, release, provenance = bot.files(version)
        for folder in ["Formula", "releases"]:
            (self.root / folder).mkdir(exist_ok=True)
        content = f'  url "https://github.com/b1ug/nb1/archive/refs/tags/v{version}.tar.gz"\n'.encode()
        record = dict(self.fixture.input, version=version)
        origin = {"formula_sha256": bot.digest(content), "release_input": record,
                  "upstream_files": {bot.producer.RENDERER: {"sha256": bot.digest(RENDERER)},
                                     bot.producer.TEMPLATE: {"sha256": bot.digest(TEMPLATE)}}}
        (self.root / formula).write_bytes(content)
        (self.root / release).write_text(json.dumps(record))
        (self.root / provenance).write_text(json.dumps(origin))

    def fetch(self, url, limit):
        if url == bot.producer.API + "/releases/latest":
            return json.dumps(self.latest).encode()
        return self.fixture.fetch(url, limit)

    def prepare(self):
        self.digest = bot.prepare(self.root, self.out, self.fetch)

    def propose(self):
        with mock.patch.object(bot.producer, "prepare", side_effect=AssertionError("write job cannot render")), \
             mock.patch.object(bot.subprocess, "run", side_effect=AssertionError("cannot execute artifacts")):
            bot.propose(self.root, self.out, self.digest, BASE, self.api, self.fetch)

    def test_prepare_only_pins_published_source_and_writes_three_files(self):
        self.prepare()
        self.assertEqual(1, self.fixture.calls.count(self.fixture.input["source_url"]))
        files = {str(f.relative_to(self.out)): f.read_bytes() for f in self.out.rglob("*") if f.is_file()}
        self.assertEqual(set(bot.files(VERSION)), set(files))
        self.assertEqual(bot.bundle_digest(files), self.digest)
        self.assertEqual(self.fixture.input, json.loads(files[bot.files(VERSION)[1]]))
        self.assertEqual([], self.api.calls)
        with self.assertRaises(FileExistsError):
            self.prepare()

    def test_only_new_stable_public_releases(self):
        for update in [dict(prerelease=True), dict(draft=True), dict(id=0), dict(published_at=None),
                       dict(html_url="https://example.invalid"), dict(target_commitish="main"),
                       dict(tag_name="1.2.3"), dict(tag_name="v1.02.3"), dict(tag_name="v1.2.3-rc.1"),
                       dict(tag_name="v1.2.3\nbranch=another"), dict(tag_name="v1.2.3+test")]:
            with self.subTest(update=update), mock.patch.dict(self.latest, update), self.assertRaises(ValueError):
                self.prepare()
        self.assertFalse(self.fixture.calls)
        self.assertFalse(self.out.exists())

    def test_current_and_older_skip_even_when_lexicographic_order_differs(self):
        for current in [VERSION, "1.10.0", "2.0.0"]:
            self.current(current)
            self.prepare()
            self.assertIsNone(self.digest)
        self.assertFalse(self.fixture.calls)
        self.assertFalse(self.out.exists())

    def test_existing_provenance_refuses_overwrite(self):
        (self.root / bot.files(VERSION)[2]).touch()
        with self.assertRaisesRegex(ValueError, "already exist"):
            self.prepare()

    def test_unknown_renderer_fails_before_execution(self):
        self.fixture = ReleaseFixture(files={bot.producer.RENDERER: b"raise RuntimeError()",
                                            bot.producer.TEMPLATE: b"changed"})
        self.fixture.ref["object"] = {"type": "tag", "sha": TAG_OBJECT}
        with mock.patch.object(bot.subprocess, "run", side_effect=AssertionError("unverified renderer ran")), \
             self.assertRaisesRegex(ValueError, "renderer changed"):
            self.prepare()
        self.assertFalse(self.out.exists())

    def test_release_change_aborts(self):
        for key, other in [("id", 50), ("prerelease", True)]:
            with mock.patch.dict(self.fixture.release, {key: other}), self.assertRaises(ValueError):
                self.prepare()
            self.assertFalse(self.out.exists())

    def test_no_execution_and_only_exact_new_ref_and_three_files(self):
        self.prepare()
        self.propose()
        paths, payloads = zip(*self.api.writes())
        self.assertEqual(("git/trees", "git/commits", "git/refs", "pulls"), paths)
        files = {entry["path"]: entry["content"] for entry in payloads[0]["tree"]}
        self.assertEqual({name: (self.out / name).read_text() for name in bot.files(VERSION)}, files)
        self.assertEqual([BASE], payloads[1]["parents"])
        self.assertEqual({"ref": "refs/heads/automation/nb1-v1.2.3", "sha": HEAD}, payloads[2])
        self.assertEqual("automation/nb1-v1.2.3", payloads[3]["head"])
        self.assertEqual("main", payloads[3]["base"])
        self.assertIn(self.fixture.input["source_sha256"], payloads[3]["body"])

    def test_closed_pr_open_formula_pr_and_orphan_branch_never_overwritten(self):
        self.prepare()
        self.api.closed = [{"number": 10}]
        self.propose()
        self.api.closed = []
        self.api.open = [{"number": 8}]
        self.api.pending = [{"filename": bot.FORMULA}]
        self.propose()
        self.api.open = []
        self.api.branch = [{"ref": "refs/heads/automation/nb1-v1.2.3"}]
        with self.assertRaisesRegex(ValueError, "branch exists"):
            self.propose()
        self.assertFalse(self.api.writes())

    def test_moved_main_moved_tag_or_changed_release_blocks_proposal(self):
        self.prepare()
        self.api.main = HEAD
        with self.assertRaisesRegex(ValueError, "main advanced"):
            self.propose()
        self.api.main = BASE
        with mock.patch.dict(self.latest, id=12), self.assertRaisesRegex(ValueError, "inconsistent review"):
            self.propose()
        self.fixture.changed_annotation = True
        with self.assertRaisesRegex(ValueError, "tag moved"):
            self.propose()
        self.assertFalse(self.api.writes())

    def test_release_changes_while_creating_unreferenced_commit(self):
        self.prepare()
        def api(path, **data):
            if path == "git/commits":
                self.latest["id"] += 1
            return self.api(path, **data)
        with self.assertRaisesRegex(ValueError, "inconsistent review files"):
            bot.propose(self.root, self.out, self.digest, BASE, api, self.fetch)
        self.assertIsNone(self.api.new_branch)

    def test_modified_artifact_symlinks_and_unexpected_files(self):
        self.prepare()
        extra = self.out / "oops.py"
        extra.write_text("raise RuntimeError()")
        with self.assertRaisesRegex(ValueError, "unexpected"):
            self.propose()
        extra.unlink()
        formula = self.out / bot.FORMULA
        formula.write_text("changed")
        with self.assertRaisesRegex(ValueError, "bundle changed"):
            self.propose()
        formula.unlink()
        formula.symlink_to(self.root / bot.FORMULA)
        with self.assertRaisesRegex(ValueError, "unexpected"):
            self.propose()
        self.assertFalse(self.api.calls)

    def test_open_pr_permission_error_never_force_updates_or_deletes_the_branch(self):
        self.prepare()
        attempts = []

        def api(path, **data):
            if path == "pulls":
                attempts.append(data)
                raise bot.subprocess.CalledProcessError(1, ["gh", "api"])
            return self.api(path, **data)

        with self.assertRaisesRegex(RuntimeError, "Inspect automation/nb1-v1.2.3"):
            bot.propose(self.root, self.out, self.digest, BASE, api, self.fetch)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(self.api.new_branch, "refs/heads/automation/nb1-v1.2.3")
        self.assertEqual([path for path, _ in self.api.writes()], ["git/trees", "git/commits", "git/refs"])

    def test_cli_rejects_untrusted_refs_forks_workflow_events_and_missing_token(self):
        env = {"GITHUB_ACTIONS": "true", "GH_TOKEN": "synthetic", "GITHUB_REPOSITORY": bot.TAP,
               "GITHUB_REF": "refs/heads/main", "GITHUB_EVENT_NAME": "workflow_dispatch"}
        with mock.patch.object(sys, "argv", ["bot", "propose", str(self.out)]), \
             mock.patch.object(bot, "propose", side_effect=AssertionError("write job started")):
            for update in [dict(GITHUB_ACTIONS=""), dict(GH_TOKEN=""), dict(GITHUB_REPOSITORY="fork/tap"),
                           dict(GITHUB_REF="refs/heads/topic"), dict(GITHUB_EVENT_NAME="pull_request")]:
                with self.subTest(update=update), mock.patch.dict(os.environ, {**env, **update}, clear=True), \
                     self.assertRaisesRegex(ValueError, "wrong workflow context"):
                    bot.main()

    def test_preparation_keeps_template_changes_for_review_with_the_same_renderer(self):
        self.fixture = ReleaseFixture(files={bot.producer.RENDERER: RENDERER,
                                            bot.producer.TEMPLATE: b'# changed fixture version @VERSION@\n'})
        self.fixture.ref["object"] = {"type": "tag", "sha": TAG_OBJECT}
        self.prepare()
        self.assertEqual((self.out / bot.FORMULA).read_text(), f"# changed fixture version {VERSION}\n")
        changed = bot.changed_template(self.root, self.out)
        self.assertEqual(changed, bot.digest(self.fixture.files[bot.producer.TEMPLATE]))
        for approval in ["", "a" * 64]:
            with self.assertRaisesRegex(ValueError, "template changed"):
                bot.propose(self.root, self.out, self.digest, BASE, self.api, self.fetch, approval)
        self.assertFalse(self.api.calls)
        bot.propose(self.root, self.out, self.digest, BASE, self.api, self.fetch, changed)
        self.assertIn("changed template", self.api.writes()[-1][1]["body"])

    def test_changed_renderer_cannot_access_writer(self):
        self.prepare()
        _, _, provenance = bot.files(VERSION)
        path = self.out / provenance
        doc = json.loads(path.read_text())
        doc["upstream_files"][bot.producer.RENDERER]["sha256"] = "f" * 64
        path.write_text(json.dumps(doc))
        self.digest = bot.bundle_digest({name: (self.out / name).read_bytes() for name in bot.files(VERSION)})
        with self.assertRaisesRegex(ValueError, "inconsistent review files"):
            self.propose()
        self.assertFalse(self.api.calls)

    def test_lightweight_tag_rejected_before_rendering(self):
        self.fixture.ref["object"] = {"type": "commit", "sha": COMMIT}
        with mock.patch.object(bot.subprocess, "run", side_effect=AssertionError("renderer ran")), \
             self.assertRaisesRegex(ValueError, "annotated tag"):
            self.prepare()
        self.assertFalse(self.out.exists())

    def test_writer_requires_annotated_tag_terminating_at_exact_commit(self):
        self.prepare()
        path = self.out / bot.files(VERSION)[2]
        record = json.loads(path.read_text())
        for chain in [[{"type": "commit", "sha": COMMIT}],
                      [{"type": "tag", "sha": TAG_OBJECT}, {"type": "commit", "sha": HEAD}]]:
            path.write_text(json.dumps(dict(record, tag_objects=chain)))
            self.digest = bot.bundle_digest({name: (self.out / name).read_bytes() for name in bot.files(VERSION)})
            with self.assertRaisesRegex(ValueError, "annotated tag"):
                self.propose()
        self.assertFalse(self.api.calls)

    def test_unchanged_template_needs_no_manual_review_digest(self):
        self.prepare()
        self.assertEqual(bot.changed_template(self.root, self.out), "")
        self.propose()
        self.assertNotIn("changed template", self.api.writes()[-1][1]["body"])

    def test_after_reviewed_three_file_update_rechecking_the_same_release_is_idle(self):
        url = b'  url "https://github.com/b1ug/nb1/archive/refs/tags/v@VERSION@.tar.gz"\n'
        self.fixture = ReleaseFixture(files={bot.producer.RENDERER: RENDERER,
                                            bot.producer.TEMPLATE: TEMPLATE.replace(b"end\n", url + b"end\n")})
        self.fixture.ref["object"] = {"type": "tag", "sha": TAG_OBJECT}
        self.prepare()
        for name in bot.files(VERSION):
            (self.root / name).write_bytes((self.out / name).read_bytes())
        self.fixture.calls.clear()
        next_out = self.root / "after"
        self.assertIsNone(bot.prepare(self.root, next_out, self.fetch))
        self.assertFalse(next_out.exists())
        self.assertFalse(self.fixture.calls)

    def test_cli_marks_changed_template_artifact_for_review(self):
        self.fixture = ReleaseFixture(files={bot.producer.RENDERER: RENDERER,
                                            bot.producer.TEMPLATE: b"# changed template\n"})
        self.fixture.ref["object"] = {"type": "tag", "sha": TAG_OBJECT}
        outputs = self.root / "outputs"
        with mock.patch.object(bot, "ROOT", self.root), \
             mock.patch.object(sys, "argv", ["bot", "prepare", str(self.out)]), \
             mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(outputs)}, clear=True), \
             mock.patch.object(bot.producer, "PublicHTTP", return_value=self.fetch):
            bot.main()
        values = dict(line.split("=", 1) for line in outputs.read_text().splitlines())
        self.assertEqual(values["changed_template"], bot.digest(b"# changed template\n"))
        self.assertEqual(values["digest"], bot.bundle_digest(
            {name: (self.out / name).read_bytes() for name in bot.files(VERSION)}))
        self.assertIn("::warning::Template changed", self.output.getvalue())
        self.assertFalse(self.api.calls)
