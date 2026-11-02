import json
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

BIN = Path(__file__).resolve().parents[1]


class DeveloperToolsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.commands = self.root / "commands"
        self.commands.mkdir()
        self.env = {
            **os.environ,
            "PATH": f"{self.commands}:{os.environ['PATH']}",
            "XDG_CACHE_HOME": str(self.root / "cache"),
            "GOTOOLCHAIN": "local",
            "GOWORK": "off",
            "GOFLAGS": "",
        }

    def command(self, name, source):
        path = self.commands / name
        path.write_text("#!/usr/bin/env python3\n" + source)
        path.chmod(0o755)
        return path

    def run_tool(self, name, *args, cwd=None):
        return subprocess.run(
            [BIN / name, *map(str, args)],
            check=False,
            cwd=cwd or self.root,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def git(self, repo, *args):
        return subprocess.run(
            ["git", "--no-pager", "-c", "commit.gpgsign=false", "-C", str(repo), *args],
            env={
                **self.env,
                "GIT_AUTHOR_NAME": "Test",
                "GIT_AUTHOR_EMAIL": "test@example.com",
                "GIT_COMMITTER_NAME": "Test",
                "GIT_COMMITTER_EMAIL": "test@example.com",
            },
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()

    def make_repo(self, name="project"):
        repo = self.root / name
        repo.mkdir()
        self.git(repo, "init", "--quiet")
        (repo / "go.mod").write_text("module example.com/project\n\ngo 1.21\n")
        self.git(repo, "add", "go.mod")
        self.git(repo, "commit", "--quiet", "-m", "Initial")
        return repo


class ArtifactTests(DeveloperToolsTests):
    def setUp(self):
        super().setUp()
        self.archive = self.root / "artifact.zip"
        with zipfile.ZipFile(self.archive, "w") as archive:
            archive.writestr("nested/test.log", "test output\n")
            archive.writestr("log.html", '<img src="screenshots/test.png">')
            archive.writestr("screenshots/test.png", b"image")
        self.calls = self.root / "gh-calls.jsonl"
        self.env.update(ARCHIVE=str(self.archive), CALLS=str(self.calls))
        self.command(
            "gh",
            """import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with open(os.environ["CALLS"], "a") as log:
    log.write(json.dumps(args) + "\\n")
endpoint = next(arg for arg in args if arg.startswith("/repos/"))
if endpoint.endswith("/zip"):
    sys.stdout.buffer.write(Path(os.environ["ARCHIVE"]).read_bytes())
elif "/artifacts?" in endpoint:
    pages = [
        {"artifacts": [{"id": 6, "name": "unrelated"}]},
        {"artifacts": [{"id": 7, "name": "e2e-logs-noble"}]},
    ]
    assert "--paginate" in args and "--slurp" in args, args
    print(json.dumps(pages))
else:
    print(json.dumps({
        "id": 42, "created_at": "2026-01-01T00:00:00Z",
        "conclusion": "failure", "event": "push", "head_sha": "abcdef123456",
    }))
""",
        )

    def download(self, repo="ubuntu/adsys", *args):
        return self.run_tool(
            "de-download-ci-workflow-artifacts",
            "--repo",
            repo,
            "--run-id",
            "42",
            "--artifact-prefix",
            "e2e-logs-",
            "--no-job-filter",
            "--extract",
            "*.log",
            *args,
        )

    def downloads(self):
        return sum(
            any(arg.endswith("/zip") for arg in json.loads(line))
            for line in self.calls.read_text().splitlines()
        )

    def test_default_cache_is_repository_scoped_and_reuses_extractions(self):
        for repo in ("ubuntu/adsys", "canonical/authd"):
            result = self.download(repo)
            self.assertEqual(result.returncode, 0, result.stderr)
            cache = self.root / "cache/desktop-engineering/artifacts" / repo
            metadata = next(cache.rglob("meta.json"))
            self.assertEqual(json.loads(metadata.read_text())["repo"], repo)
            self.assertEqual(
                (metadata.parent / "nested/test.log").read_text(), "test output\n"
            )
        result = self.download()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.downloads(), 2)

    def test_explicit_output_does_not_reuse_another_repository_or_legacy_cache(self):
        output = self.root / "shared output"
        for repo in ("ubuntu/adsys", "canonical/authd"):
            result = self.download(repo, "--output", output)
            self.assertEqual(result.returncode, 0, result.stderr)
        metadata = next(output.rglob("meta.json"))
        legacy = json.loads(metadata.read_text())
        del legacy["repo"]
        metadata.write_text(json.dumps(legacy))
        result = self.download("canonical/authd", "--output", output)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.downloads(), 3)

    def test_html_dependencies_and_missing_files_are_downloaded(self):
        result = self.download("ubuntu/adsys", "--extract", "*.html")
        self.assertEqual(result.returncode, 0, result.stderr)
        screenshot = next((self.root / "cache").rglob("test.png"))
        screenshot.unlink()
        result = self.download("ubuntu/adsys", "--extract", "*.html")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(screenshot.is_file())
        self.assertEqual(self.downloads(), 2)

    def test_exact_artifact_selection_searches_all_pages(self):
        result = self.run_tool(
            "de-download-ci-workflow-artifacts",
            "--repo",
            "ubuntu/adsys",
            "--run-id",
            "42",
            "--artifact",
            "missing",
            "--artifact",
            "e2e-logs-noble",
            "--no-job-filter",
            "--extract",
            "*.log",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.downloads(), 1)

    def test_invalid_repo_cannot_escape_the_cache_namespace(self):
        for repo in ("../adsys", "ubuntu/..", "ubuntu/.", "/ubuntu/adsys"):
            with self.subTest(repo=repo):
                result = self.download(repo)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("owner/repository", result.stderr)
        self.assertFalse(self.calls.exists())


class GoToolTests(DeveloperToolsTests):
    def setUp(self):
        super().setUp()
        self.repo = self.make_repo("project with spaces")
        self.tools = self.repo / "tools"
        self.tools.mkdir()
        (self.tools / "go.mod").write_text(
            "module example.com/project/tools\n\ngo 1.21\n\nrequire (\n"
            "\tgithub.com/golangci/golangci-lint/v2 v2.6.2\n"
            "\tgolang.org/x/vuln v1.1.4\n)\n"
        )
        self.env["REAL_GO"] = shutil.which("go")
        self.command(
            "go",
            """import json, os, sys
if sys.argv[1:4] == ["mod", "edit", "-json"]:
    os.execv(os.environ["REAL_GO"], [os.environ["REAL_GO"], *sys.argv[1:]])
print(json.dumps({
    "args": sys.argv[1:], "cwd": os.getcwd(),
    "cache": os.environ.get("GOLANGCI_LINT_CACHE"),
}))
""",
        )

    def test_tools_use_target_pins_and_preserve_arguments(self):
        for tool, package, version in (
            (
                "golangci-lint",
                "github.com/golangci/golangci-lint/v2/cmd/golangci-lint",
                "v2.6.2",
            ),
            ("govulncheck", "golang.org/x/vuln/cmd/govulncheck", "v1.1.4"),
        ):
            with self.subTest(tool=tool):
                result = self.run_tool(
                    "de-go-tool", tool, "-C", self.repo, "--", "path with spaces"
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                call = json.loads(result.stdout)
                self.assertEqual(
                    call["args"], ["run", f"{package}@{version}", "path with spaces"]
                )
                self.assertEqual(call["cwd"], str(self.repo))

    def test_lint_cache_is_isolated_for_linked_worktrees(self):
        linked = self.root / "linked"
        self.git(self.repo, "add", "tools/go.mod")
        self.git(self.repo, "commit", "--quiet", "-m", "Pin tools")
        self.git(self.repo, "worktree", "add", "--detach", str(linked))
        caches = []
        for repo in (self.repo, linked):
            result = self.run_tool("de-go-tool", "golangci-lint", "-C", repo, "run")
            self.assertEqual(result.returncode, 0, result.stderr)
            cache = json.loads(result.stdout)["cache"]
            self.assertEqual(
                cache,
                self.git(repo, "rev-parse", "--absolute-git-dir")
                + "/golangci-lint-cache",
            )
            caches.append(cache)
        self.assertNotEqual(*caches)

    def test_missing_pin_is_an_error_not_latest(self):
        (self.tools / "go.mod").write_text("module example.com/tools\n\ngo 1.21\n")
        result = self.run_tool("de-go-tool", "govulncheck", "-C", self.repo, "./...")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("pinned golang.org/x/vuln version", result.stderr)
        self.assertEqual(result.stdout, "")
        (self.tools / "go.mod").unlink()
        result = self.run_tool("de-go-tool", "golangci-lint", "-C", self.repo)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("pin github.com/golangci/golangci-lint/v2", result.stderr)


class DependencyReportTests(DeveloperToolsTests):
    def test_dependency_changes_and_empty_reports(self):
        repo = self.make_repo()
        base = self.git(repo, "rev-parse", "HEAD")
        (repo / "go.mod").write_text(
            "module example.com/project\n\ngo 1.21\n\n"
            "toolchain go1.21.0\n\nrequire (\n"
            "\texample.com/dependency v1.2.3\n)\n"
        )
        self.git(repo, "add", "go.mod")
        self.git(repo, "commit", "--quiet", "-m", "Add dependency")
        result = self.run_tool("de-updated-go-dependencies", base, cwd=repo)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout, "- toolchain go1.21.0\n- example.com/dependency v1.2.3\n"
        )
        result = self.run_tool("de-updated-go-dependencies", "HEAD", cwd=repo)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        result = self.run_tool("de-updated-go-dependencies", "missing-ref", cwd=repo)
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
