#!/usr/bin/env python3
"""Tests select-skeleton-ref.py against a fixture skeleton repository, and checks
that reusable-update-from-skeleton.yml applies the tag it selects.

  uv run --no-project --with packaging --with pyyaml python3 .github/tests/select-skeleton-ref.test.py
"""
import importlib.util
import os
import pathlib
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent / "scripts" / "select-skeleton-ref.py"
WORKFLOW = HERE.parent / "workflows" / "reusable-update-from-skeleton.yml"

spec = importlib.util.spec_from_file_location("select_skeleton_ref", SCRIPT)
ssr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ssr)

GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                          text=True, env=GIT_ENV).stdout.strip()


class SelectSkeletonRefTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = pathlib.Path(cls.tmp.name)
        origin = root / "origin"
        git(root, "init", "--quiet", "--initial-branch=main", str(origin))
        for tag in ("0.9.0", "0.10.0", "0.10.1-rc.0"):
            git(origin, "commit", "--quiet", "--allow-empty", "-m", tag)
            git(origin, "tag", tag)
        git(origin, "tag", "not-a-version")
        # A higher tag on an unreviewed branch, and one on a commit no branch contains.
        git(origin, "switch", "--quiet", "-c", "unreviewed")
        git(origin, "commit", "--quiet", "--allow-empty", "-m", "unreviewed")
        git(origin, "tag", "0.11.0")
        # A tag with the branch's short name, on the unreviewed commit.
        git(origin, "tag", "origin/main")
        cls.unreviewed = git(origin, "rev-parse", "HEAD")
        git(origin, "switch", "--quiet", "main")
        orphan = git(origin, "commit-tree", "-m", "orphan", git(origin, "rev-parse", "HEAD^{tree}"))
        git(origin, "tag", "0.12.0", orphan)
        # A version tag that doesn't point at a commit.
        git(origin, "tag", "0.13.0", git(origin, "rev-parse", "HEAD^{tree}"))
        # The workflow's clone: partial, no checkout, then every tag fetched.
        cls.clone = root / "skeleton"
        git(root, "clone", "--quiet", "--filter=blob:none", "--no-checkout", origin.as_uri(), str(cls.clone))
        git(cls.clone, "fetch", "--quiet", "--tags", "origin")
        cls.root = root

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def answers(self, src="gh:launchbynttdata/launch-terraform-skeleton", commit="0.9.0"):
        path = self.root / f"answers-{abs(hash((src, commit)))}.yml"
        path.write_text(f"# Changes here will be overwritten by Copier\n_commit: {commit}\n_src_path: {src}\n"
                        "provider: aws\nlist_value:\n  - _src_path: elsewhere\n")
        return str(path)

    def raw_answers(self, content):
        path = self.root / f"raw-{abs(hash(content))}.yml"
        path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        return str(path)

    def test_fixture_has_the_tags_it_needs(self):
        tags = set(git(self.clone, "tag", "--list").split())
        self.assertTrue({"0.9.0", "0.10.0", "0.10.1-rc.0", "0.11.0", "0.12.0", "0.13.0", "not-a-version",
                         "origin/main"} <= tags,
                        tags)

    # --- good cases ---------------------------------------------------------------

    def test_stable_picks_the_newest_stable_tag_on_main_and_skips_the_others(self):
        tag, skipped = ssr.select(self.answers(), str(self.clone), prereleases=False)
        self.assertEqual(tag, "0.10.0")
        self.assertEqual(skipped, ["0.13.0", "0.12.0", "0.11.0"])

    def test_recopy_doesnt_need_a_valid_recorded_version(self):
        for commit in ("0.11.0", "0.9.0-3-gabc1234", "''"):
            with self.subTest(commit=commit):
                tag, _ = ssr.select(self.answers(commit=commit), str(self.clone), False, recopy=True)
                self.assertEqual(tag, "0.10.0")

    def test_recopy_doesnt_validate_the_recorded_version(self):
        src = "_src_path: gh:launchbynttdata/launch-terraform-skeleton\n"
        for name, body in (("missing", src), ("null", src + "_commit:\n"), ("number", src + "_commit: 1.0\n"),
                           ("comment", src + "_commit: 0.9.0 # pinned\n")):
            with self.subTest(name):
                self.assertEqual(ssr.select(self.raw_answers(body), str(self.clone), False, recopy=True)[0], "0.10.0")

    def test_a_byte_order_mark_is_accepted(self):
        body = "\ufeff_commit: 0.9.0\n_src_path: gh:launchbynttdata/launch-terraform-skeleton\n"
        self.assertEqual(ssr.select(self.raw_answers(body), str(self.clone), False)[0], "0.10.0")

    def test_recopy_still_checks_the_source_strictly(self):
        for name, body, reason in (
            ("line separator", "_commit: 0.9.0\nx: y\u2028_src_path: gh:launchbynttdata/launch-terraform-skeleton\n",
             "gives _src_path differently"),
            ("not a string", "_commit: 0.9.0\n_src_path: [gh:launchbynttdata/launch-terraform-skeleton]\n",
             "no string _src_path"),
        ):
            with self.subTest(name), self.assertRaisesRegex(ValueError, reason):
                ssr.select(self.raw_answers(body), str(self.clone), False, recopy=True)

    def test_a_key_that_isnt_printable_ascii_is_refused(self):
        src = "_src_path: gh:launchbynttdata/launch-terraform-skeleton\n"
        for name, key in (("zero-width space", "_commit\u200b"), ("accented", "caf\u00e9")):
            with self.subTest(name), self.assertRaisesRegex(ValueError, "key that isn't printable ASCII"):
                ssr.select(self.raw_answers(src + "_commit: 0.9.0\n" + key + ": 0.10.0\n"), str(self.clone), False)

    def test_a_missing_answers_file_is_refused(self):
        with self.assertRaisesRegex(ValueError, "can't be read"):
            ssr.select(str(self.root / "does-not-exist.yml"), str(self.clone), False)

    def test_recopy_still_refuses_another_source_and_a_downgrade(self):
        with self.assertRaisesRegex(ValueError, "names source"):
            ssr.select(self.answers(src="gh:someone/skel", commit="junk"), str(self.clone), False, recopy=True)
        with self.assertRaisesRegex(ValueError, "not downgrading"):
            ssr.select(self.answers(commit="0.10.1-rc.0"), str(self.clone), False, recopy=True)

    def test_cli_recopy_flag(self):
        r = subprocess.run(["python3", str(SCRIPT), "--answers", self.answers(commit="0.11.0"), "--skeleton",
                            str(self.clone), "--recopy"], capture_output=True, text=True, env=GIT_ENV)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "0.10.0"), r.stderr)

    def test_prereleases_pick_the_newest_tag_on_main(self):
        tag, _ = ssr.select(self.answers(), str(self.clone), prereleases=True)
        self.assertEqual(tag, "0.10.1-rc.0")

    def test_already_current_is_not_a_downgrade(self):
        tag, _ = ssr.select(self.answers(commit="0.10.0"), str(self.clone), prereleases=False)
        self.assertEqual(tag, "0.10.0")

    def test_https_and_dot_git_sources_are_accepted(self):
        for src in ("https://github.com/launchbynttdata/launch-terraform-skeleton.git",
                    "https://github.com/launchbynttdata/launch-terraform-skeleton/",
                    "'gh:launchbynttdata/launch-terraform-skeleton'"):
            self.assertEqual(ssr.select(self.answers(src=src), str(self.clone), False)[0], "0.10.0", src)

    def test_a_nested_src_path_key_is_ignored(self):
        self.assertEqual(ssr.answers(self.answers())["_src_path"], "gh:launchbynttdata/launch-terraform-skeleton")

    def test_cli_prints_the_tag_and_warns_about_skipped_tags(self):
        r = subprocess.run(["python3", str(SCRIPT), "--answers", self.answers(), "--skeleton", str(self.clone)],
                           capture_output=True, text=True, env={**GIT_ENV, "GITHUB_ACTIONS": "true"})
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "0.10.0"), r.stderr)
        self.assertIn("::warning::skipped skeleton tag 0.11.0", r.stderr)
        self.assertIn("::warning::skipped skeleton tag 0.12.0", r.stderr)

    # --- bad cases ------------------------------------------------------------------

    def test_another_source_is_refused(self):
        for src in ("gh:someone/launch-terraform-skeleton", "https://github.com/launchbynttdata/other",
                    "gh:launchbynttdata/launch-terraform-skeleton-fork", "''"):
            with self.subTest(src=src), self.assertRaisesRegex(ValueError, "names source"):
                ssr.select(self.answers(src=src), str(self.clone), False)
        with self.assertRaisesRegex(ValueError, "no string _src_path"):
            ssr.select(self.answers(src=""), str(self.clone), False)

    def test_downgrade_is_refused(self):
        with self.assertRaisesRegex(ValueError, "not downgrading"):
            ssr.select(self.answers(commit="0.10.1-rc.0"), str(self.clone), prereleases=False)

    def test_a_missing_branch_is_refused(self):
        with self.assertRaisesRegex(ValueError, "refs/remotes/origin/does-not-exist isn't in"):
            ssr.select(self.answers(), str(self.clone), False, branch="refs/remotes/origin/does-not-exist")

    def test_a_tag_named_like_the_branch_doesnt_stand_in_for_it(self):
        tag, skipped = ssr.select(self.answers(), str(self.clone), prereleases=False)
        self.assertEqual(tag, "0.10.0")
        self.assertIn("0.11.0", skipped)
        with self.assertRaisesRegex(ValueError, "'0.11.0', which is not a version tag"):
            ssr.select(self.answers(commit="0.11.0"), str(self.clone), False)

    def test_a_recorded_version_that_is_not_a_version_tag_on_main_is_refused(self):
        for commit in (f"'{self.unreviewed}'", f"'{self.unreviewed[:12]}'", "0.11.0", "0.12.0",
                       "0.13.0", "not-a-version", "0.9.9", "main", "''"):
            with self.subTest(commit=commit), \
                    self.assertRaisesRegex(ValueError, "not a version tag on refs/remotes/origin/main"):
                ssr.select(self.answers(commit=commit), str(self.clone), prereleases=True)

    def test_answers_read_differently_by_a_line_reader_and_yaml_are_refused(self):
        header = "# NEVER EDIT MANUALLY\n\n"
        src = "_src_path: gh:launchbynttdata/launch-terraform-skeleton\n"
        for name, body in (
            ("line separator", "_commit: 0.9.0\nx: y\u2028_src_path: https://github.com/someone/skel\n"),
            ("next line", src + "x: y\u0085_commit: 0.11.0\n"),
            ("explicit key", src + "? _commit\n: 0.11.0\n"),
            ("quoted with comment", '_commit: "0.9.0" # note\n' + src),
        ):
            with self.subTest(name), self.assertRaisesRegex(ValueError, "differently"):
                ssr.select(self.raw_answers(header + body), str(self.clone), prereleases=True)

    def test_a_key_given_twice_is_refused(self):
        src = "_src_path: gh:launchbynttdata/launch-terraform-skeleton\n"
        for name, body, key in (
            ("valid last", "_commit: 0.11.0\n" + src + "_commit: 0.9.0\n", "_commit"),
            ("invalid last", "_commit: 0.9.0\n" + src + "_commit: 0.11.0\n", "_commit"),
            ("source", src + "_commit: 0.9.0\n" + src, "_src_path"),
            ("quoted key", '"_commit": 0.11.0\n' + src + "_commit: 0.9.0\n", "_commit"),
            ("tagged key", "!!str _commit: 0.11.0\n" + src + "_commit: 0.9.0\n", "_commit"),
            ("escaped key", '"\\x5fcommit": 0.11.0\n' + src + "_commit: 0.9.0\n", "_commit"),
            ("explicit key", "? _commit\n: 0.11.0\n" + src + "_commit: 0.9.0\n", "_commit"),
            ("nested", src + "_commit: 0.9.0\nnested:\n  a: 1\n  a: 2\n", "a"),
        ):
            with self.subTest(name), self.assertRaisesRegex(ValueError, f"'{key}' is given more than once"):
                ssr.select(self.raw_answers(body), str(self.clone), prereleases=True)
        with self.assertRaisesRegex(ValueError, "'_commit' is given more than once"):
            ssr.select(self.raw_answers("_commit: 0.9.0\n" + src + "_commit: 0.9.0\n"), str(self.clone), False,
                       recopy=True)

    def test_an_indented_key_is_not_a_recorded_value(self):
        body = ("_commit: 0.9.0\n_src_path: gh:launchbynttdata/launch-terraform-skeleton\n"
                "nested:\n  _commit: 0.11.0\n  _src_path: elsewhere\n")
        self.assertEqual(ssr.select(self.raw_answers(body), str(self.clone), False)[0], "0.10.0")

    def test_malformed_answers_files_are_refused(self):
        src = "_src_path: gh:launchbynttdata/launch-terraform-skeleton\n"
        for name, content, reason in (
            ("not a mapping", "- 0.9.0\n", "not a mapping"),
            ("empty", "", "not a mapping"),
            ("no _commit", src, "no string _commit"),
            ("number", src + "_commit: 0.10\n", "no string _commit"),
            ("no _src_path", "_commit: 0.9.0\n", "no string _src_path"),
            ("invalid yaml", src + "_commit: [0.9.0\n", "can't be read"),
            ("not utf-8", src.encode() + b"_commit: 0.9.0\nx: \xff\n", "can't be read"),
            ("utf-16", (src + "_commit: 0.9.0\n").encode("utf-16"), "can't be read"),
        ):
            with self.subTest(name), self.assertRaisesRegex(ValueError, reason):
                ssr.select(self.raw_answers(content), str(self.clone), prereleases=True)

    def test_refs_are_resolved_exactly(self):
        origin = self.root / "no-remote-branch"
        git(self.root, "init", "--quiet", "--initial-branch=main", str(origin))
        git(origin, "commit", "--quiet", "--allow-empty", "-m", "unreviewed")
        git(origin, "tag", "0.9.0")
        git(origin, "tag", "refs/remotes/origin/main")
        with self.assertRaisesRegex(ValueError, "refs/remotes/origin/main isn't in"):
            ssr.select(self.answers(), str(origin), False)
        git(origin, "tag", "refs/tags/0.9.1")
        self.assertIsNone(ssr.commit_of(str(origin), "refs/tags/0.9.1"))
        self.assertIsNotNone(ssr.commit_of(str(origin), "refs/tags/0.9.0"))

    def test_no_qualifying_tag_on_main_is_refused(self):
        origin = self.root / "prereleases-only"
        git(self.root, "init", "--quiet", "--initial-branch=main", str(origin))
        git(origin, "commit", "--quiet", "--allow-empty", "-m", "rc")
        git(origin, "tag", "0.1.0-rc.0")
        with self.assertRaisesRegex(ValueError, "no stable version tag of the skeleton is on refs/heads/main"):
            ssr.select(self.answers(commit="0.1.0-rc.0"), str(origin), False, branch="refs/heads/main")

    def test_cli_exits_1_with_the_reason(self):
        r = subprocess.run(["python3", str(SCRIPT), "--answers", self.answers(src="gh:x/y"), "--skeleton",
                            str(self.clone)], capture_output=True, text=True, env=GIT_ENV)
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("names source", r.stderr)

    # --- wiring ---------------------------------------------------------------------

    def test_workflow_applies_the_selected_tag(self):
        text = WORKFLOW.read_text()
        self.assertIn("id: select-skeleton-ref", text)
        self.assertIn("/${{ job.workflow_sha }}/.github/scripts/select-skeleton-ref.py", text)
        step = text[text.index("id: select-skeleton-ref"):text.index("id: run-updates")]
        commands = [l.strip() for l in step.splitlines() if not l.strip().startswith("#")]
        ref = [l for l in commands if l.startswith("REF=$(")]
        self.assertEqual(ref, ['REF=$(uv run --no-project --with packaging --with pyyaml python3 "$SCRIPT" '
                               '--answers .copier-answers.yml --skeleton "$SKELETON" "${FLAGS[@]}")'])
        self.assertIn("RECOPY: ${{ inputs.recopy }}", commands)
        recopy = commands.index('if [ "$RECOPY" == "true" ]; then')
        self.assertEqual(commands[recopy + 1:recopy + 3], ["FLAGS+=(--recopy)", "fi"])
        # The copier step must recopy exactly when selection was told it would.
        run = text[text.index("id: run-updates"):text.index("id: commit-and-push")]
        run_commands = [l.strip() for l in run.splitlines() if not l.strip().startswith("#")]
        self.assertIn("RECOPY: ${{ inputs.recopy }}", run_commands)
        recopy = run_commands.index('if [ "$RECOPY" == "true" ]; then')
        self.assertEqual([l for l in run_commands if l.startswith("COPIER_CMD=")],
                         ['COPIER_CMD="update"', 'COPIER_CMD="recopy"'])
        self.assertEqual(run_commands[recopy - 2:recopy + 2],
                         ['COPIER_CMD="update"', 'COPIER_FLAGS="--defaults --trust --vcs-ref $SKELETON_REF"',
                          'if [ "$RECOPY" == "true" ]; then', 'COPIER_CMD="recopy"'])
        self.assertIn("SKELETON_REF: ${{ steps.select-skeleton-ref.outputs.ref }}", text)
        self.assertIn('COPIER_FLAGS="--defaults --trust --vcs-ref $SKELETON_REF"', text)
        self.assertIn('if [ -z "$SKELETON_REF" ]; then', text)
        self.assertLess(text.index("id: select-skeleton-ref"), text.index("id: run-updates"))
        copier_calls = [l for l in text.splitlines() if "uv run copier" in l]
        self.assertEqual(len(copier_calls), 2, copier_calls)
        self.assertTrue(all("$COPIER_FLAGS" in l for l in copier_calls), copier_calls)


if __name__ == "__main__":
    unittest.main(verbosity=1)
