import argparse
import base64
import json
import os
import re
import shlex
import subprocess
import sys
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

BIN = Path(__file__).resolve().parents[1] / "bin"
REPOSITORY = r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"


def command(args, cwd):
    return subprocess.run(
        args, cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def git(root, *args):
    return command(["git", "--no-pager", *args], root)


def api(root, endpoint):
    return json.loads(command(["gh", "api", endpoint], root))


def github_repository(url):
    if url.startswith("git@github.com:"):
        path = url.removeprefix("git@github.com:")
    else:
        parsed = urlsplit(url)
        if parsed.hostname != "github.com":
            return None
        path = parsed.path.lstrip("/")
    path = path.removesuffix(".git").rstrip("/")
    return path if re.fullmatch(REPOSITORY, path) else None


def repository(directory, expected=None):
    root = Path(git(directory, "rev-parse", "--show-toplevel"))
    if expected is None:
        return root, None
    identities = []
    for remote in git(root, "remote").splitlines():
        identity = github_repository(git(root, "remote", "get-url", remote))
        if identity:
            if identity.casefold() == expected.casefold():
                return root, remote
            identities.append(identity)
    for identity in identities:
        metadata = api(root, f"repos/{identity}")
        parent = (metadata.get("parent") or {}).get("full_name", "")
        if parent.casefold() == expected.casefold():
            return root, f"https://github.com/{expected}.git"
    raise ValueError(
        f"The URL refers to {expected}, but {root} has no matching repository "
        "or fork remote. Select the correct checkout with --repo-dir."
    )


def parse_url(value, task):
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username:
        raise ValueError("Expected an HTTPS issue, review, or GitHub Actions URL.")
    if task == "fix-issue" and parsed.netloc != "github.com":
        match = re.fullmatch(r"/browse/([A-Z][A-Z0-9_]*-\d+)/?", parsed.path)
        if match and not parsed.fragment:
            return None, match.group(1), f"https://{parsed.netloc}"
        raise ValueError("Expected a GitHub issue or Jira /browse/KEY-123 URL.")
    if parsed.netloc != "github.com":
        raise ValueError("Expected a github.com URL.")
    patterns = {
        "fix-issue": rf"/({REPOSITORY})/issues/(\d+)/?",
        "address-review-comment": rf"/({REPOSITORY})/pull/(\d+)/?",
        "debug-ci-job": rf"/({REPOSITORY})/actions/runs/(\d+)/job/(\d+)/?",
    }
    match = re.fullmatch(patterns[task], parsed.path)
    if not match:
        raise ValueError(f"Unrecognized URL for {task}: {value}")
    if task == "address-review-comment":
        fragment = re.fullmatch(
            r"(discussion_r|issuecomment-|pullrequestreview-)(\d+)", parsed.fragment
        )
        if not fragment:
            raise ValueError("The PR URL must identify a comment or review.")
        return *match.groups(), fragment.groups()
    if parsed.fragment:
        raise ValueError("Unexpected URL fragment.")
    if task == "debug-ci-job":
        query = parse_qs(parsed.query, keep_blank_values=True)
        numbers = query.get("pr", [])
        if len(numbers) > 1 or (numbers and not numbers[0].isdigit()):
            raise ValueError("Invalid PR number in the job URL.")
        return *match.groups(), numbers[0] if numbers else None
    return *match.groups(), None


def worktree(root, branch, *, base=None, intellij=False):
    args = [str(BIN / "de-worktree"), "-C", str(root)]
    if base:
        args.extend(["--base", base])
    if intellij:
        args.append("--intellij")
    args.append(branch)
    result = subprocess.run(
        args, cwd=root, check=True, stdout=subprocess.PIPE, text=True
    )
    path = Path(result.stdout.strip())
    if not path.is_dir():
        raise ValueError(f"Worktree was not created: {path}")
    print(f"Worktree: {path}", file=sys.stderr)
    return path


def ensure_commit(root, source, sha):
    if not isinstance(sha, str) or not re.fullmatch(r"[a-fA-F0-9]{40,64}", sha):
        raise ValueError("GitHub did not provide a valid head commit.")
    present = subprocess.run(
        ["git", "--no-pager", "cat-file", "-e", f"{sha}^{{commit}}"],
        cwd=root,
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if present.returncode != 0:
        git(root, "fetch", "--no-recurse-submodules", "--no-tags", source, sha)
    return sha


def jira_title(server, key, credentials):
    settings = {}
    if (
        not (os.environ.get("JIRA_API_TOKEN") and os.environ.get("JIRA_EMAIL"))
        and credentials.is_file()
    ):
        for line in credentials.read_text().splitlines():
            field, separator, value = line.partition(":")
            if separator:
                settings[field.strip()] = value.strip().strip("\"'")
    token = os.environ.get("JIRA_API_TOKEN") or settings.get("token")
    email = os.environ.get("JIRA_EMAIL") or settings.get("user")
    if not token or not email:
        raise ValueError(
            "Set JIRA_API_TOKEN and JIRA_EMAIL, or provide Jira credentials "
            "with user/token fields using --jira-credentials."
        )
    auth = base64.b64encode(f"{email}:{token}".encode()).decode()
    request = urllib.request.Request(
        f"{server}/rest/api/3/issue/{key}?fields=summary",
        headers={"Authorization": f"Basic {auth}", "Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)["fields"]["summary"]


def fix_issue(args):
    expected, number, server = parse_url(args.url, "fix-issue")
    root, _ = repository(args.repo_dir, expected)
    if expected:
        title = api(root, f"repos/{expected}/issues/{number}")["title"]
    else:
        title = jira_title(server, number, args.jira_credentials.expanduser())
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:30].rstrip("-")
    path = worktree(root, f"{number}-{slug or 'issue'}", intellij=args.intellij)
    return path, f"Fix the issue at {args.url}"


def review_comment(args):
    expected, number, (kind, comment_id) = parse_url(args.url, "address-review-comment")
    root, source = repository(args.repo_dir, expected)
    endpoints = {
        "discussion_r": f"repos/{expected}/pulls/comments/{comment_id}",
        "issuecomment-": f"repos/{expected}/issues/comments/{comment_id}",
        "pullrequestreview-": f"repos/{expected}/pulls/{number}/reviews/{comment_id}",
    }
    comment = api(root, endpoints[kind])
    pr = api(root, f"repos/{expected}/pulls/{number}")
    # Comment IDs are repository-wide, not scoped to the PR in the URL.
    linked_pr = comment.get("pull_request_url") or comment.get("issue_url")
    if linked_pr and linked_pr.rstrip("/").rsplit("/", 1)[-1] != number:
        raise ValueError("The comment does not belong to the PR in the URL.")
    branch = pr["head"]["ref"]
    head_repo = (pr["head"].get("repo") or {}).get("full_name")
    default_branch = (pr["base"].get("repo") or {}).get("default_branch")
    if head_repo != expected or branch == default_branch:
        branch = f"pr-{number}-{branch}"
    base = ensure_commit(root, source, pr["head"].get("sha"))
    path = worktree(root, branch, base=base, intellij=args.intellij)
    reviewer = (comment.get("user") or {}).get("login", "a reviewer")
    location = ""
    if comment.get("path"):
        line = comment.get("line") or comment.get("original_line")
        location = f"\nFile: {comment['path']}, line: {line}"
    reply = " (a reply in an existing thread)" if comment.get("in_reply_to_id") else ""
    prompt = (
        f"Evaluate review feedback from {reviewer} on {args.url}{reply}."
        "\nBefore making changes, check each point against the current PR diff and "
        "surrounding code. Only act on feedback that is technically valid, makes "
        "sense in context, and is within the scope of the PR. Explain why you "
        "skip any feedback that does not meet these criteria."
        f"{location}\nComment: {comment.get('body') or ''}"
    )
    return path, prompt


def debug_job(args):
    expected, run_id, job_id, explicit_pr = parse_url(args.url, "debug-ci-job")
    root, source = repository(args.repo_dir, expected)
    run = api(root, f"repos/{expected}/actions/runs/{run_id}")
    job = api(root, f"repos/{expected}/actions/jobs/{job_id}")
    if str(job.get("run_id")) != run_id:
        raise ValueError("The job does not belong to the workflow run in the URL.")
    head_repo = (run.get("head_repository") or {}).get("full_name")
    if head_repo and head_repo.casefold() != expected.casefold():
        if not re.fullmatch(REPOSITORY, head_repo):
            raise ValueError("GitHub returned an invalid head repository.")
        source = f"https://github.com/{head_repo}.git"
    sha = ensure_commit(root, source, run.get("head_sha"))
    branch = f"debug-ci-job-{run_id}-{job_id}"
    pr_number = explicit_pr
    if not pr_number:
        # Associated PRs can target a fork, where numbers refer to different PRs.
        for associated_pr in run.get("pull_requests") or []:
            number = associated_pr.get("number")
            url = f"https://api.github.com/repos/{expected}/pulls/{number}"
            if associated_pr.get("url", "").casefold() == url.casefold():
                pr_number = number
                break
    if pr_number:
        pr = api(root, f"repos/{expected}/pulls/{pr_number}")
        branch = pr["head"]["ref"]
        head_repo = (pr["head"].get("repo") or {}).get("full_name")
        default_branch = (pr["base"].get("repo") or {}).get("default_branch")
        if head_repo != expected or branch == default_branch:
            branch = f"pr-{pr_number}-{branch}"
    path = worktree(root, branch, base=sha, intellij=args.intellij)
    context = f"{expected}, event {run.get('event')}, branch {run.get('head_branch')}"
    if pr_number:
        context += f", PR {expected}#{pr_number}"
    prompt = (
        f"Debug the failed GitHub Actions job at {args.url} for {context}. "
        f"The workflow ran at commit {sha}. "
        "The worktree may contain newer commits or local changes; preserve existing work. "
        f"Inspect the failed job logs with `gh run view {run_id} --job "
        f"{job_id} --log-failed --repo {expected}`, identify the exact "
        "root cause from the available evidence, implement the fix, and run "
        "relevant tests. If the evidence is insufficient, do not guess or "
        "claim a fix. Add the smallest targeted diagnostic instrumentation "
        "needed to identify the cause next time, without exposing secrets, "
        "and explain what evidence was missing."
    )
    return path, prompt


def guake_call(method, *args):
    return command(
        [
            "gdbus",
            "call",
            "--session",
            "--dest",
            "org.guake3.RemoteControl",
            "--object-path",
            "/org/guake3/RemoteControl",
            "--method",
            f"org.guake3.RemoteControl.{method}",
            *[json.dumps(arg, ensure_ascii=False) for arg in args],
        ],
        None,
    )


def launch(args, path, prompt):
    if args.print_prompt:
        print(prompt)
    elif args.terminal == "guake":
        agent = shlex.join(["copilot", *args.agent_arg, "-i"])
        # A single execute_command avoids the race between tab creation and focus.
        script = (
            f" cd {shlex.quote(str(path))} && "
            f"_p={shlex.quote(prompt)} && "
            'if [ -n "$ZSH_VERSION" ]; then '
            "vared -p $'Edit prompt, then press Enter:\\n' _p; "
            "else read -e -i \"$_p\" -p $'Edit prompt, then press Enter:\\n' _p; "
            f'fi && {agent} "$_p"\n'
        )
        guake_call("execute_command", script)
        guake_call("show")
        print("Prompt staged in Guake; edit it and press Enter.")
    else:
        subprocess.run(["copilot", *args.agent_arg, "-i", prompt], cwd=path, check=True)


def main():
    task = sys.argv[1]
    parser = argparse.ArgumentParser(
        prog=f"de-{task}",
        description="Create/open a worktree and prepare a Copilot task.",
    )
    parser.add_argument("url")
    parser.add_argument("-C", "--repo-dir", type=Path, default=Path.cwd())
    parser.add_argument("--terminal", choices=("current", "guake"), default="current")
    parser.add_argument(
        "--intellij", action=argparse.BooleanOptionalAction, default=False
    )
    parser.add_argument(
        "--agent-arg",
        action="append",
        default=[],
        help="Explicit Copilot argument; use --agent-arg=--flag.",
    )
    parser.add_argument(
        "--print-prompt",
        action="store_true",
        help="Prepare the worktree and print the prompt without launching.",
    )
    if task == "fix-issue":
        parser.add_argument(
            "--jira-credentials", type=Path, default=Path.home() / ".jira_credentials"
        )
    args = parser.parse_args(sys.argv[2:])
    try:
        path, prompt = {
            "fix-issue": fix_issue,
            "address-review-comment": review_comment,
            "debug-ci-job": debug_job,
        }[task](args)
        launch(args, path, prompt)
    except subprocess.CalledProcessError as error:
        parser.exit(1, f"Error: {error.stderr or error}\n")
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()
