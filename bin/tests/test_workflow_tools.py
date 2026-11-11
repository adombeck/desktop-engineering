import io
import json
import os
import runpy
import shlex
import shutil
import subprocess
from pathlib import Path
from unittest import mock

from test_developer_tools import BIN, DeveloperToolsTests


class WorktreeTests(DeveloperToolsTests):
    def setUp(self):
        super().setUp()
        self.repo = self.make_repo("project with spaces")
        self.command("gh", "pass\n")

    def create(self, branch, *options, cwd=None):
        result = self.run_tool("de-worktree", *options, branch, cwd=cwd or self.repo)
        self.assertEqual(result.returncode, 0, result.stderr)
        path = Path(result.stdout.strip())
        self.assertTrue(path.is_dir(), result.stdout)
        return path

    def test_creation_from_nested_and_linked_checkouts_uses_main_repo_name(self):
        nested = self.repo / "nested"
        nested.mkdir()
        path = self.create("feature/topic", cwd=nested)
        self.assertEqual(path, self.root / "project with spaces-feature-topic")
        other = self.create("other", cwd=path)
        self.assertEqual(other, self.root / "project with spaces-other")
        self.assertEqual(self.create("feature/topic", cwd=other), path)
        collision = self.run_tool("de-worktree", "feature-topic", cwd=self.repo)
        self.assertNotEqual(collision.returncode, 0)
        self.assertIn("exists but is not the worktree", collision.stderr)

    def test_explicit_remote_base_does_not_redirect_pushes_to_the_base(self):
        self.git(self.repo, "branch", "-M", "main")
        base = self.git(self.repo, "rev-parse", "HEAD")
        remote = self.root / "remote.git"
        self.git(self.repo, "clone", "--bare", str(self.repo), str(remote))
        self.git(self.repo, "remote", "add", "origin", str(remote))
        self.git(self.repo, "fetch", "origin")
        self.git(self.repo, "config", "branch.autoSetupMerge", "true")
        self.git(self.repo, "config", "push.default", "upstream")
        self.git(self.repo, "config", "core.hooksPath", "/dev/null")

        path = self.create("feature", "--base", "origin/main")
        self.assertEqual(self.git(path, "rev-parse", "HEAD"), base)
        self.assertEqual(
            self.git(path, "for-each-ref", "--format=%(upstream)", "refs/heads/feature"),
            "",
        )
        (path / "change").write_text("feature change\n")
        self.git(path, "add", "change")
        self.git(path, "commit", "--quiet", "-m", "Feature change")
        head = self.git(path, "rev-parse", "HEAD")
        self.git(path, "push", "-u", "origin", "feature")
        self.assertEqual(
            self.git(self.repo, "--git-dir", str(remote), "rev-parse", "refs/heads/main"),
            base,
        )
        self.assertEqual(
            self.git(self.repo, "--git-dir", str(remote), "rev-parse", "refs/heads/feature"),
            head,
        )

    def test_matching_remote_feature_branch_keeps_its_upstream(self):
        self.git(self.repo, "remote", "add", "origin", str(self.repo))
        self.git(self.repo, "update-ref", "refs/remotes/origin/feature", "HEAD")
        path = self.create("feature")
        self.assertEqual(
            self.git(path, "rev-parse", "--abbrev-ref", "@{upstream}"),
            "origin/feature",
        )

    def test_intellij_setup_is_opt_in_and_drops_workspace_state(self):
        idea = self.repo / ".idea"
        idea.mkdir()
        (idea / "project with spaces.iml").write_text("module")
        (idea / "modules.xml").write_text('file="project with spaces.iml"')
        (idea / "workspace.xml").write_text(
            '<project>\n<component name="GOROOT">\n'
            '<path value="/go"/>\n</component>\n'
            '<component name="UserState"/>\n</project>\n'
        )
        plain = self.create("plain")
        self.assertFalse((plain / ".idea").exists())
        configured = self.create("ide", "--intellij")
        self.assertTrue((configured / ".idea/project with spaces-ide.iml").exists())
        workspace = (configured / ".idea/workspace.xml").read_text()
        self.assertIn('name="GOROOT"', workspace)
        self.assertIn('value="/go"', workspace)
        self.assertNotIn("UserState", workspace)
        self.assertIn('directory=""', (configured / ".idea/vcs.xml").read_text())
        (idea / "workspace.xml").unlink()
        without_session = self.create("ide-without-session", "--intellij")
        self.assertTrue((without_session / ".idea").is_dir())
        self.assertFalse((without_session / ".idea/workspace.xml").exists())

    def test_cleanup_respects_default_branch_current_main_and_dirty_worktrees(self):
        self.git(self.repo, "branch", "-M", "trunk")
        self.git(self.repo, "update-ref", "refs/remotes/origin/trunk", "HEAD")
        self.git(
            self.repo,
            "symbolic-ref",
            "refs/remotes/origin/HEAD",
            "refs/remotes/origin/trunk",
        )
        self.git(self.repo, "switch", "-c", "development")
        default = self.create("trunk")
        done = self.create("done")
        current = self.create("current")
        dirty = self.create("dirty")
        (dirty / "uncommitted").write_text("keep")
        continued = self.create("continued")
        old_head = self.git(continued, "rev-parse", "HEAD")
        (continued / "new-work").write_text("not part of the merged PR")
        self.git(continued, "add", "new-work")
        self.git(continued, "commit", "--quiet", "-m", "Continue after merge")
        self.command("gh", f"print({old_head!r})\n")
        result = self.run_tool("de-worktree", "--cleanup", "--force", cwd=current)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(done.exists())
        self.assertTrue(self.repo.is_dir())
        self.assertTrue(current.is_dir())
        self.assertTrue(default.is_dir())
        self.assertTrue((continued / "new-work").is_file())
        self.assertTrue((dirty / "uncommitted").is_file())
        self.assertEqual(self.git(self.repo, "branch", "--show-current"), "development")

    def test_named_submodules_keep_main_checkout_and_support_target_ref_setup(self):
        component = self.make_repo("component")
        before = self.git(self.repo, "rev-parse", "HEAD")
        self.git(
            self.repo,
            "-c",
            "protocol.file.allow=always",
            "submodule",
            "add",
            "--name",
            "broker name",
            str(component),
            "nested/component dir",
        )
        self.git(self.repo, "commit", "--quiet", "-am", "Add component")
        with_component = self.git(self.repo, "rev-parse", "HEAD")
        old_component = self.git(component, "rev-parse", "HEAD")
        source_component = self.repo / "nested/component dir"
        (source_component / "new").write_text("new component commit")
        self.git(source_component, "add", "new")
        self.git(source_component, "commit", "--quiet", "-m", "New component")
        new_component = self.git(source_component, "rev-parse", "HEAD")
        self.git(self.repo, "commit", "--quiet", "-am", "Update component")
        path = self.create("old-component", "--base", with_component)
        self.assertEqual(
            self.git(path / "nested/component dir", "rev-parse", "HEAD"),
            old_component,
        )
        self.assertEqual(self.git(source_component, "rev-parse", "HEAD"), new_component)
        target = self.create("before-component", "--base", before)
        result = self.run_tool(
            "de-worktree",
            "--setup-submodule",
            "nested/component dir",
            with_component,
            cwd=target,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.git(target, "reset", "--hard", with_component)
        self.assertEqual(
            self.git(target / "nested/component dir", "rev-parse", "HEAD"),
            old_component,
        )
        uninitialized = self.root / "uninitialized"
        self.git(
            self.repo, "clone", "--no-checkout", str(self.repo), str(uninitialized)
        )
        before_status = self.git(uninitialized, "status", "--porcelain")
        self.env["GIT_ALLOW_PROTOCOL"] = "file"
        native = self.create("native-init", "--base", with_component, cwd=uninitialized)
        self.assertEqual(
            self.git(native / "nested/component dir", "rev-parse", "HEAD"),
            old_component,
        )
        self.assertEqual(
            self.git(uninitialized, "status", "--porcelain"), before_status
        )
        without_component = self.create(
            "native-before-component", "--base", before, cwd=uninitialized
        )
        result = self.run_tool(
            "de-worktree",
            "--setup-submodule",
            "nested/component dir",
            with_component,
            cwd=without_component,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.git(without_component, "reset", "--hard", with_component)
        self.assertEqual(
            self.git(without_component / "nested/component dir", "rev-parse", "HEAD"),
            old_component,
        )


class WorkflowLauncherTests(DeveloperToolsTests):
    def setUp(self):
        super().setUp()
        self.repo = self.make_repo("adsys")
        self.git(
            self.repo, "remote", "add", "origin", "https://github.com/ubuntu/adsys.git"
        )
        self.upstream = self.make_repo("upstream")
        (self.upstream / "fix").write_text("run commit")
        self.git(self.upstream, "add", "fix")
        self.git(self.upstream, "commit", "--quiet", "-m", "Run commit")
        self.sha = self.git(self.upstream, "rev-parse", "HEAD")
        self.git(self.upstream, "update-ref", "refs/pull/12/head", self.sha)
        self.responses = self.root / "responses.json"
        self.agent_calls = self.root / "agent.json"
        self.guake_calls = self.root / "guake.jsonl"
        self.env.update(
            REAL_GIT=shutil.which("git"),
            FETCH_REPO=str(self.upstream),
            GH_RESPONSES=str(self.responses),
            AGENT_CALLS=str(self.agent_calls),
            GUAKE_CALLS=str(self.guake_calls),
        )
        self.command(
            "git",
            """import os, sys
args = sys.argv[1:]
if "fetch" in args:
    if os.environ.get("REJECT_FETCH"):
        sys.exit("unnecessary fetch for a locally available commit")
    if os.environ.get("REJECT_RECURSIVE_FETCH") and "--no-recurse-submodules" not in args:
        sys.exit("recursive fetch reached a stale submodule checkout")
    index = args.index("fetch") + 1
    while args[index].startswith("-"):
        index += 1
    args[index] = os.environ["FETCH_REPO"]
os.execv(os.environ["REAL_GIT"], [os.environ["REAL_GIT"], *args])
""",
        )
        self.command(
            "gh",
            """import json, os, sys
from pathlib import Path
assert sys.argv[1] == "api", sys.argv
responses = json.loads(Path(os.environ["GH_RESPONSES"]).read_text())
print(json.dumps(responses[sys.argv[2]]))
""",
        )
        self.command(
            "copilot",
            """import json, os, sys
from pathlib import Path
Path(os.environ["AGENT_CALLS"]).write_text(json.dumps({
    "args": sys.argv[1:], "cwd": os.getcwd(),
}))
""",
        )
        self.command(
            "gdbus",
            """import json, os, sys
with open(os.environ["GUAKE_CALLS"], "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
""",
        )

    def test_github_issue_uses_selected_repo_and_current_terminal_without_permission_flags(
        self,
    ):
        self.responses.write_text(
            json.dumps(
                {
                    "repos/ubuntu/adsys/issues/7": {"title": "Fix policy parsing"},
                }
            )
        )
        result = self.run_tool(
            "de-fix-issue",
            "https://github.com/ubuntu/adsys/issues/7",
            "--repo-dir",
            self.repo,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        call = json.loads(self.agent_calls.read_text())
        self.assertEqual(call["cwd"], str(self.root / "adsys-7-fix-policy-parsing"))
        self.assertEqual(
            call["args"],
            ["-i", "Fix the issue at https://github.com/ubuntu/adsys/issues/7"],
        )
        self.assertFalse(self.guake_calls.exists())

    def test_wrong_repository_is_rejected_before_creating_a_worktree(self):
        self.responses.write_text(json.dumps({"repos/ubuntu/adsys": {}}))
        result = self.run_tool(
            "de-fix-issue",
            "https://github.com/other/project/issues/7",
            "--repo-dir",
            self.repo,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no matching repository", result.stderr)
        self.assertFalse(self.agent_calls.exists())
        self.assertEqual(len(self.git(self.repo, "worktree", "list").splitlines()), 1)

    def test_fork_checkout_matches_its_parent_repository(self):
        self.git(
            self.repo,
            "remote",
            "set-url",
            "origin",
            "git@github.com:contributor/adsys.git",
        )
        self.responses.write_text(
            json.dumps(
                {
                    "repos/contributor/adsys": {
                        "parent": {"full_name": "ubuntu/adsys"}
                    },
                    "repos/ubuntu/adsys/issues/7": {"title": "Fix issue in fork"},
                }
            )
        )
        result = self.run_tool(
            "de-fix-issue",
            "https://github.com/ubuntu/adsys/issues/7",
            "--repo-dir",
            self.repo,
            "--print-prompt",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.root / "adsys-7-fix-issue-in-fork").is_dir())

    def test_all_review_url_types_checkout_fork_head_and_preserve_comment_text(self):
        self.git(self.repo, "config", "fetch.recurseSubmodules", "true")
        self.env["REJECT_RECURSIVE_FETCH"] = "1"
        body = 'Please fix "quotes", $variables and $(commands).\nSecond line.'
        comment = {
            "body": body,
            "user": {"login": "reviewer"},
            "path": "file.go",
            "line": 8,
        }
        pr = {
            "head": {
                "ref": "fix",
                "sha": self.sha,
                "repo": {"full_name": "contributor/adsys"},
            },
            "base": {"repo": {"default_branch": "trunk"}},
        }
        cases = (
            ("discussion_r123", "pulls/comments/123"),
            ("issuecomment-456", "issues/comments/456"),
            ("pullrequestreview-789", "pulls/12/reviews/789"),
        )
        for fragment, endpoint in cases:
            with self.subTest(fragment=fragment):
                self.responses.write_text(
                    json.dumps(
                        {
                            "repos/ubuntu/adsys/pulls/12": pr,
                            f"repos/ubuntu/adsys/{endpoint}": comment,
                        }
                    )
                )
                result = self.run_tool(
                    "de-address-review-comment",
                    f"https://github.com/ubuntu/adsys/pull/12#{fragment}",
                    "--repo-dir",
                    self.repo,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                call = json.loads(self.agent_calls.read_text())
                path = Path(call["cwd"])
                self.assertEqual(path.name, "adsys-pr-12-fix")
                self.assertEqual(self.git(path, "rev-parse", "HEAD"), self.sha)
                self.assertIn(body, call["args"][-1])

    def test_review_uses_exact_head_and_only_fetches_missing_commit(self):
        (self.upstream / "later").write_text("newer than the PR metadata")
        self.git(self.upstream, "add", "later")
        self.git(self.upstream, "commit", "--quiet", "-m", "Later commit")
        self.git(self.upstream, "update-ref", "refs/pull/12/head", "HEAD")
        self.responses.write_text(
            json.dumps(
                {
                    "repos/ubuntu/adsys/pulls/12": {
                        "head": {
                            "ref": "fix",
                            "sha": self.sha,
                            "repo": {"full_name": "ubuntu/adsys"},
                        },
                        "base": {"repo": {"default_branch": "trunk"}},
                    },
                    "repos/ubuntu/adsys/pulls/comments/123": {
                        "body": "Fix this",
                        "pull_request_url": "https://api.github.com/repos/ubuntu/adsys/pulls/12",
                    },
                }
            )
        )
        for already_local in (False, True):
            with self.subTest(already_local=already_local):
                if already_local:
                    self.env["REJECT_FETCH"] = "1"
                result = self.run_tool(
                    "de-address-review-comment",
                    "https://github.com/ubuntu/adsys/pull/12#discussion_r123",
                    "--repo-dir",
                    self.repo,
                    "--print-prompt",
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                path = self.root / "adsys-fix"
                self.assertEqual(self.git(path, "rev-parse", "HEAD"), self.sha)
                self.assertFalse((path / "later").exists())

    def test_ci_push_without_pr_uses_exact_run_commit_not_current_branch_head(self):
        self.git(self.repo, "config", "fetch.recurseSubmodules", "true")
        self.env["REJECT_RECURSIVE_FETCH"] = "1"
        (self.upstream / "later").write_text("newer than the run")
        self.git(self.upstream, "add", "later")
        self.git(self.upstream, "commit", "--quiet", "-m", "Later commit")
        self.responses.write_text(
            json.dumps(
                {
                    "repos/ubuntu/adsys/actions/runs/42": {
                        "head_sha": self.sha,
                        "head_branch": "trunk",
                        "event": "push",
                        "pull_requests": [],
                    },
                    "repos/ubuntu/adsys/actions/jobs/99": {"run_id": 42},
                }
            )
        )
        result = self.run_tool(
            "de-debug-ci-job",
            "https://github.com/ubuntu/adsys/actions/runs/42/job/99",
            "--repo-dir",
            self.repo,
            "--print-prompt",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        path = self.root / "adsys-debug-ci-job-42-99"
        self.assertEqual(self.git(path, "rev-parse", "HEAD"), self.sha)
        self.assertFalse((path / "later").exists())
        self.assertIn("--log-failed --repo ubuntu/adsys", result.stdout)
        self.assertFalse(self.agent_calls.exists())

    def test_ci_pull_request_reuses_its_worktree_without_resetting_local_work(self):
        branch = "authctl-goldens-pflag-1.1.0"
        path = self.root / "existing-pr-checkout"
        self.git(self.repo, "fetch", str(self.upstream), self.sha)
        self.git(self.repo, "worktree", "add", "-b", branch, str(path), self.sha)
        (path / "local").write_text("newer local commit\n")
        self.git(path, "add", "local")
        self.git(path, "commit", "--quiet", "-m", "Local work after CI")
        head = self.git(path, "rev-parse", "HEAD")
        (path / "fix").write_text("uncommitted work\n")
        self.env["REJECT_FETCH"] = "1"
        for explicit_pr in (False, True):
            with self.subTest(explicit_pr=explicit_pr):
                self.responses.write_text(json.dumps({
                    "repos/ubuntu/adsys/actions/runs/42": {
                        "head_sha": self.sha,
                        "head_branch": branch,
                        "event": "pull_request",
                        "pull_requests": [] if explicit_pr else [{
                            "number": 12,
                            "url": "https://api.github.com/repos/ubuntu/adsys/pulls/12",
                        }],
                    },
                    "repos/ubuntu/adsys/actions/jobs/99": {"run_id": 42},
                    "repos/ubuntu/adsys/pulls/12": {
                        "head": {
                            "ref": branch,
                            "repo": {"full_name": "ubuntu/adsys"},
                        },
                        "base": {"repo": {"default_branch": "trunk"}},
                    },
                }))
                url = "https://github.com/ubuntu/adsys/actions/runs/42/job/99"
                result = self.run_tool(
                    "de-debug-ci-job", url + ("?pr=12" if explicit_pr else ""),
                    "--repo-dir", self.repo,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                call = json.loads(self.agent_calls.read_text())
                self.assertEqual(call["cwd"], str(path))
                self.assertEqual(self.git(path, "rev-parse", "HEAD"), head)
                self.assertEqual((path / "fix").read_text(), "uncommitted work\n")
                self.assertIn(self.sha, call["args"][-1])
                self.assertNotIn("was created from", call["args"][-1])
                self.assertFalse((self.root / "adsys-debug-ci-job-42-99").exists())

    def test_ci_pull_request_creates_branch_at_run_commit_and_isolates_fork_names(self):
        for head_repo, branch, expected_branch in (
            ("ubuntu/adsys", "feature", "feature"),
            ("contributor/adsys", "feature", "pr-12-feature"),
            ("ubuntu/adsys", "trunk", "pr-12-trunk"),
        ):
            with self.subTest(head_repo=head_repo, branch=branch):
                self.responses.write_text(json.dumps({
                    "repos/ubuntu/adsys/actions/runs/42": {
                        "head_sha": self.sha,
                        "head_branch": branch,
                        "head_repository": {"full_name": head_repo},
                        "event": "pull_request",
                        "pull_requests": [{
                            "number": 12,
                            "url": "https://api.github.com/repos/ubuntu/adsys/pulls/12",
                        }],
                    },
                    "repos/ubuntu/adsys/actions/jobs/99": {"run_id": 42},
                    "repos/ubuntu/adsys/pulls/12": {
                        "head": {
                            "ref": branch,
                            "repo": {"full_name": head_repo},
                        },
                        "base": {"repo": {"default_branch": "trunk"}},
                    },
                }))
                result = self.run_tool(
                    "de-debug-ci-job",
                    "https://github.com/ubuntu/adsys/actions/runs/42/job/99",
                    "--repo-dir", self.repo, "--print-prompt",
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                path = self.root / f"adsys-{expected_branch}"
                self.assertTrue(path.is_dir(), result.stderr)
                self.assertEqual(self.git(path, "rev-parse", "HEAD"), self.sha)

    def test_ci_job_ignores_pr_associations_from_other_repositories(self):
        foreign_pr = {
            "number": 31,
            "url": "https://api.github.com/repos/contributor/adsys/pulls/31",
        }
        for event, associated_prs, expected_branch in (
            ("schedule", [foreign_pr], "debug-ci-job-42-99"),
            (
                "pull_request",
                [
                    foreign_pr,
                    {
                        "number": 12,
                        "url": "https://api.github.com/repos/ubuntu/adsys/pulls/12",
                    },
                ],
                "feature",
            ),
        ):
            with self.subTest(event=event):
                self.responses.write_text(json.dumps({
                    "repos/ubuntu/adsys/actions/runs/42": {
                        "head_sha": self.sha,
                        "head_branch": "trunk" if event == "schedule" else "feature",
                        "event": event,
                        "pull_requests": associated_prs,
                    },
                    "repos/ubuntu/adsys/actions/jobs/99": {"run_id": 42},
                    "repos/ubuntu/adsys/pulls/12": {
                        "head": {
                            "ref": "feature",
                            "repo": {"full_name": "ubuntu/adsys"},
                        },
                        "base": {"repo": {"default_branch": "trunk"}},
                    },
                }))
                result = self.run_tool(
                    "de-debug-ci-job",
                    "https://github.com/ubuntu/adsys/actions/runs/42/job/99",
                    "--repo-dir", self.repo, "--print-prompt",
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                path = self.root / f"adsys-{expected_branch}"
                self.assertEqual(self.git(path, "rev-parse", "HEAD"), self.sha)
                self.assertNotIn("PR ubuntu/adsys#31", result.stdout)
                if event == "schedule":
                    self.assertNotIn(", PR ", result.stdout)
                else:
                    self.assertIn("PR ubuntu/adsys#12", result.stdout)

    def test_guake_is_opt_in_and_preserves_editable_prompt_and_explicit_agent_args(
        self,
    ):
        self.responses.write_text(
            json.dumps(
                {
                    "repos/ubuntu/adsys/issues/7": {"title": "Quoted issue"},
                }
            )
        )
        result = self.run_tool(
            "de-fix-issue",
            "https://github.com/ubuntu/adsys/issues/7",
            "--repo-dir",
            self.repo,
            "--terminal",
            "guake",
            "--agent-arg=--autopilot",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        execute, show = map(json.loads, self.guake_calls.read_text().splitlines())
        script = json.loads(execute[-1])
        self.assertIn("copilot --autopilot -i", script)
        self.assertIn("vared -p", script)
        self.assertIn("read -e -i", script)
        self.assertIn(shlex.quote(str(self.root / "adsys-7-quoted-issue")), script)
        self.assertTrue(show[-1].endswith(".show"))
        self.assertFalse(self.agent_calls.exists())
        checked = subprocess.run(
            ["bash", "-n"], input=script, text=True, capture_output=True, check=False
        )
        self.assertEqual(checked.returncode, 0, checked.stderr)

    def test_guake_review_prompt_preserves_non_bmp_unicode_without_surrogate_escapes(
        self,
    ):
        body = (
            'Please fix \U0001f600 and \U0001f680: "quotes", $variables.\nSecond line.'
        )
        self.responses.write_text(
            json.dumps(
                {
                    "repos/ubuntu/adsys/pulls/12": {
                        "head": {
                            "ref": "fix",
                            "sha": self.sha,
                            "repo": {"full_name": "ubuntu/adsys"},
                        },
                        "base": {"repo": {"default_branch": "trunk"}},
                    },
                    "repos/ubuntu/adsys/pulls/12/reviews/789": {
                        "body": body,
                        "user": {"login": "reviewer"},
                    },
                }
            )
        )
        result = self.run_tool(
            "de-address-review-comment",
            "https://github.com/ubuntu/adsys/pull/12#pullrequestreview-789",
            "--repo-dir",
            self.repo,
            "--terminal",
            "guake",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        execute, _ = map(json.loads, self.guake_calls.read_text().splitlines())
        # GVariant does not combine JSON's UTF-16 surrogate pairs.
        self.assertIn("\U0001f600".encode("utf-8"), execute[-1].encode("utf-8"))
        self.assertIn("\U0001f680".encode("utf-8"), execute[-1].encode("utf-8"))
        self.assertIn(body, json.loads(execute[-1]))

    def test_ci_job_from_another_run_is_rejected(self):
        self.responses.write_text(
            json.dumps(
                {
                    "repos/ubuntu/adsys/actions/runs/42": {"head_sha": self.sha},
                    "repos/ubuntu/adsys/actions/jobs/99": {"run_id": 41},
                }
            )
        )
        result = self.run_tool(
            "de-debug-ci-job",
            "https://github.com/ubuntu/adsys/actions/runs/42/job/99",
            "--repo-dir",
            self.repo,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not belong", result.stderr)
        self.assertFalse((self.root / "adsys-debug-ci-job-42-99").exists())

    def test_jira_credentials_support_existing_file(self):
        functions = runpy.run_path(str(BIN.parent / "lib/de-workflow.py"))
        credentials = self.root / "jira_credentials"
        credentials.write_text("user: test@example.com\ntoken: test-token\n")
        response = io.BytesIO(b'{"fields":{"summary":"Policy issue"}}')
        with (
            mock.patch.dict(os.environ, {"JIRA_EMAIL": "", "JIRA_API_TOKEN": ""}),
            mock.patch("urllib.request.urlopen", return_value=response) as request,
        ):
            title = functions["jira_title"](
                "https://jira.example.com", "TEAM-1", credentials
            )
        self.assertEqual(title, "Policy issue")
        self.assertTrue(
            request.call_args.args[0].get_header("Authorization").startswith("Basic ")
        )
        self.assertEqual(request.call_args.kwargs["timeout"], 30)
