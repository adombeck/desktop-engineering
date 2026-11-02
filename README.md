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

### Contributing to the developer tools

```bash
python3 -m unittest discover -s bin/tests -v
shellcheck bin/de-*
```
