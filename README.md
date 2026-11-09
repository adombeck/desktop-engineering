# Desktop Team Engineering Resources

A collection of resources to standardise the Team's engineering processes and templates.

## Local developer tools

The `bin/de-*` commands are shared by projects such as authd and adsys.
Add this checkout's `bin` directory to your `PATH`:

```bash
export PATH="$HOME/projects/desktop-engineering/bin:$PATH"
```

They run against the current project, not the desktop-engineering checkout.
They require Bash, Git, and the dependencies listed below. No installation in
each project, Git hook, IDE, terminal emulator, or coding agent is required.

### GitHub Actions artifacts

`de-download-ci-workflow-artifacts` requires authenticated `gh`, `jq`, `unzip`,
and GNU coreutils. It downloads selected files, including HTML reports' local
dependencies, and reuses matching extractions. By default, artifacts are cached
under `${XDG_CACHE_HOME:-$HOME/.cache}/desktop-engineering/artifacts/<owner>/<repo>`.
Use `--output` to select another directory; metadata prevents reuse across
repositories even when the output directory is shared. Existing metadata without
a repository identifier is refreshed once.

For example, download adsys E2E logs:

```bash
de-download-ci-workflow-artifacts \
    --repo ubuntu/adsys --workflow e2e-tests.yaml --branch main --days 14 \
    --artifact-prefix e2e-logs- --no-job-filter --extract '*'
```

Or authd Go test logs:

```bash
de-download-ci-workflow-artifacts \
    --repo canonical/authd --workflow qa.yaml --branch main --days 14 \
    --artifact-prefix authd-go-tests-coverage-artifacts \
    --job 'Go Tests with Coverage Collection' --extract '*.log'
```

For a specific run, replace workflow, branch, and date options with
`--run-id <id>`. See `--help` for exact artifact-name selection and other options.
Artifact names and formats are project policy: adsys's QA workflow does not
currently publish the gotestfmt logs used by authd's test-log analyzer.

### Go tools and dependency reports

`de-go-tool` requires Go and `jq`. From any Git checkout, it runs
`golangci-lint` or `govulncheck` at the version pinned in that project's
`tools/go.mod`. It fails if the module or version is missing, rather than
silently using `latest`. Go downloads the pinned tool on first use.
The golangci-lint cache is isolated per worktree.

```bash
cd ~/projects/adsys
de-go-tool golangci-lint run
de-updated-go-dependencies origin/main

cd ~/projects/authd
de-go-tool golangci-lint run
# Requires golang.org/x/vuln to be pinned in tools/go.mod:
de-go-tool govulncheck ./...
```

Use `de-go-tool golangci-lint -C <directory> run` to target another directory.
Tool arguments are forwarded unchanged after the first positional argument or
`--`. `de-updated-go-dependencies <old-ref> [<new-ref>]` reports added requirement
and toolchain lines from `go.mod`, defaults to `HEAD`, and does not change the
checkout. No dependency changes is a successful, empty report.

Project presets and validation policies stay in the consuming repository.
Project-specific builds, E2E provisioning, and Git hooks are not installed by
these tools.

### Worktrees and task launchers

`de-worktree <branch>` creates or reuses a worktree and prints its absolute path.
Paths are based on the main checkout, even when called from a linked worktree
or subdirectory. Existing worktrees are reused without resetting local work;
unrelated directories at the expected path are rejected.

```bash
cd ~/projects/adsys
cd "$(de-worktree fix-policy)"
# Select a starting ref for a new branch:
de-worktree --base origin/main another-fix
```

Submodules remain supported, including named submodules and
`--setup-submodule <path> <ref>` before resetting a linked worktree to a ref
which adds that submodule. IntelliJ configuration copying, VCS mapping repair,
and stale per-project cache cleanup require explicit `--intellij`.

`de-worktree --cleanup` discovers the default branch and offers to remove clean,
merged linked worktrees and their branches. It never removes the main checkout
or the invoking worktree. `--base <ref>` overrides the comparison ref.
Squash-merged branches must still point at the merged PR's head commit, so a
reused branch with newer commits is not removed. `--force` skips confirmation
and lets Git remove clean worktrees containing submodules; dirty worktrees
are still skipped. Removal failures are not bypassed by recursively deleting
the directory.

The Python 3 launchers share repository discovery and worktree handling:

| Command | Input | Worktree |
| --- | --- | --- |
| `de-fix-issue` | GitHub issue or Jira issue URL | Issue key/number and title slug |
| `de-address-review-comment` | PR comment, thread comment, or review URL | PR head, fetched from the base repository; fork branches use a `pr-<number>-` prefix |
| `de-debug-ci-job` | GitHub Actions job URL | PR branch worktree when associated with a PR (fork/default branches get a `pr-<number>-` prefix); otherwise a dedicated `debug-ci-job-<run>-<job>` branch. New branches start at the run's exact head commit |

Use them from the target checkout, or pass `--repo-dir <directory>`.
GitHub URLs must match a checkout remote or its GitHub fork parent; a mismatch
is rejected before creating a worktree. CI jobs do not need an associated PR,
so push, tag, manual, and scheduled runs can be investigated too.

By default the launchers run `copilot` in the current terminal with the prepared
prompt. `--print-prompt` prepares the worktree and prints the prompt without
starting an agent. `--terminal guake` stages an editable prompt through `gdbus`
and requires Guake. `--intellij` enables the optional IDE setup; neither is
required by default. Agent permission/autopilot flags are never added
implicitly; opt in with repeated `--agent-arg=--flag` arguments.

```bash
de-fix-issue 'https://github.com/ubuntu/adsys/issues/123' --print-prompt
de-debug-ci-job 'https://github.com/ubuntu/adsys/actions/runs/123/job/456'
de-address-review-comment \
    'https://github.com/ubuntu/adsys/pull/123#discussion_r456' --terminal guake
```

Jira tasks target the selected checkout. Authentication accepts `JIRA_EMAIL`
and `JIRA_API_TOKEN`, or a credentials file with `user:` and `token:` fields
(`~/.jira_credentials`, overridable with `--jira-credentials`).
These tools do not push, post comments, resolve threads, or modify GitHub/Jira
resources themselves.

### Contributing to the developer tools

```bash
python3 -m unittest discover -s bin/tests -v
shellcheck bin/de-*
```
