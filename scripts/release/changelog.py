#!/usr/bin/env python3
"""Release notes of a platform release, from the Conventional Commits since the last stable tag.

    python3 scripts/release/changelog.py --version 1.2.0 --to <sha> [--since v1.1.0] \\
        --repo owner/contractum [--candidate v1.2.0-rc.1] [--server-url https://github.com] \\
        [--api-url https://api.github.com] [--output notes.md]

The notes of a release candidate and of its promotion both cover every commit since the previous
stable tag (``--since``; without it, the whole history: the first release). A promotion names the
candidate it promotes (``--candidate``) at the top.

``main`` is squash-merged, so one commit there is one pull request. Each squash commit whose
subject ends in ``(#NN)`` is expanded into the pull request's own commits through the GitHub API
(``GET /repos/{repo}/pulls/{n}/commits``; the token comes from ``GITHUB_TOKEN`` and is never
printed). Merge commits inside a pull request are skipped. When a pull request's own commits are
all left-out types, its squash subject stands in for them. When the API cannot list a pull
request's commits, its squash subject is listed instead and the notes say so in a visible note.

The notes open with Highlights: the squash subjects (pull request titles) of the breaking,
feature and security pull requests. The detailed change groups follow, in order: Breaking changes,
Features, Fixes, Security (``security`` commits and ``fix(security)``), Performance and Other
changes (``refactor``, ``revert``, dependency updates and subjects that are not Conventional
Commits). ``docs``, ``test``, ``ci``, ``style``, ``build`` and ``chore`` commits are left out.
Inside a group the lines are sorted by scope (a number-only scope such as ``16-01`` is not shown);
each links its pull request or, without one, its commit, and identical lines appear once with all
their links. The image and chart references of the version, how to install the Python SDK and CLI
from the wheel attached to the release (or run the CLI image) and how to verify them close the
notes in a collapsed section. Standard library only.
"""

from __future__ import annotations

import argparse
import dataclasses
import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

# next_version.py sits next to this file: Python puts the script's directory first on sys.path.
from next_version import Commit, git, is_dependency_update, parse_commit, parse_tag, read_commits

GROUPS = ("Breaking changes", "Features", "Fixes", "Security", "Performance", "Other changes")
HIGHLIGHT_GROUPS = frozenset({"Breaking changes", "Features", "Security"})
OTHER_TYPES = frozenset({"refactor", "revert"})
COMPONENTS = ("identity", "contracts", "validation", "audit", "mail", "api-docs", "ui")
# A planning id (`16-01`, `17`) is no reader-facing scope.
NUMERIC_SCOPE = re.compile(r"^\d+(?:[-.]\d+)*$")

API_TIMEOUT_S = 20
PER_PAGE = 100
MAX_PAGES = 3  # the API lists at most 250 commits of one pull request

# (url, headers) -> the decoded JSON body. Raises ApiError.
Transport = Callable[[str, Mapping[str, str]], object]
# pull request number -> its own commits, oldest first. Raises ApiError.
PullRequestCommits = Callable[[int], list[Commit]]


class ApiError(Exception):
    """The GitHub API did not list a pull request's commits. The message carries no secret."""


def group_of(commit: Commit) -> str | None:
    """The notes section of ``commit``, or None when it is left out of the notes."""
    if commit.breaking:
        return "Breaking changes"
    if commit.type is None:
        return "Other changes"
    if commit.type == "feat":
        return "Features"
    if commit.type == "security" or (commit.type == "fix" and commit.scope == "security"):
        return "Security"
    if commit.type == "fix":
        return "Fixes"
    if commit.type == "perf":
        return "Performance"
    if commit.type in OTHER_TYPES or is_dependency_update(commit):
        return "Other changes"
    return None


# --- the GitHub API -------------------------------------------------------------------------------


def default_api_url(server_url: str) -> str:
    """``GITHUB_API_URL`` (set in Actions), else the API of ``server_url``."""
    from_env = os.environ.get("GITHUB_API_URL", "").strip()
    if from_env:
        return from_env
    server = server_url.rstrip("/")
    return "https://api.github.com" if server == "https://github.com" else f"{server}/api/v3"


def urllib_transport(url: str, headers: Mapping[str, str]) -> object:
    scheme = urllib.parse.urlsplit(url).scheme
    if scheme not in {"https", "http"}:
        raise ApiError("the API URL is not http(s)")
    if scheme != "https" and any(name.lower() == "authorization" for name in headers):
        # A token never travels in clear text; plain http is only for the unauthenticated test.
        raise ApiError("the API URL is not https, so the token is not sent")
    plain = {name: value for name, value in headers.items() if name.lower() != "authorization"}
    request = urllib.request.Request(url, headers=plain)  # noqa: S310 - http(s) checked above
    for name, value in headers.items():
        if name.lower() == "authorization":
            # Not copied to a redirected request, so a redirect to another host never gets it.
            request.add_unredirected_header(name, value)
    try:
        with urllib.request.urlopen(request, timeout=API_TIMEOUT_S) as response:  # noqa: S310 - http(s) checked above
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        raise ApiError(f"HTTP {error.code}") from None
    except urllib.error.URLError as error:
        raise ApiError(f"not reachable: {error.reason}") from None
    except (OSError, ValueError, http.client.HTTPException) as error:
        # Timeouts, resets, a body that is not JSON, a body cut short (IncompleteRead).
        raise ApiError(type(error).__name__) from None


def _commit_of(item: object, number: int) -> Commit | None:
    """One entry of the pull request commit list; None for a merge commit."""
    if not isinstance(item, dict):
        raise ApiError("unexpected response")
    sha, detail, parents = item.get("sha"), item.get("commit"), item.get("parents", [])
    message = detail.get("message") if isinstance(detail, dict) else None
    if not isinstance(sha, str) or not isinstance(message, str) or not isinstance(parents, list):
        raise ApiError("unexpected response")
    if len(parents) > 1:
        return None
    subject, _, body = message.partition("\n")
    return dataclasses.replace(parse_commit(sha, subject, body), pull_request=number)


def github_pull_request_commits(
    api_url: str, repo: str, token: str | None, transport: Transport = urllib_transport
) -> PullRequestCommits:
    """Lists a pull request's own commits, page by page, oldest first."""
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "contractum-release-notes",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    base = api_url.rstrip("/")

    def fetch(number: int) -> list[Commit]:
        commits: list[Commit] = []
        for page in range(1, MAX_PAGES + 1):
            url = f"{base}/repos/{repo}/pulls/{number}/commits?per_page={PER_PAGE}&page={page}"
            data = transport(url, headers)
            if not isinstance(data, list):
                raise ApiError("unexpected response")
            for item in data:
                commit = _commit_of(item, number)
                if commit is not None:
                    commits.append(commit)
            if len(data) < PER_PAGE:
                break
        return commits

    return fetch


# --- expansion ------------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Expansion:
    """The commits the notes list (oldest first) and the pull requests listed by title only."""

    commits: list[Commit]
    unexpanded: list[tuple[int, str]]  # (pull request, why)


def expand(commits: Sequence[Commit], fetch: PullRequestCommits | None) -> Expansion:
    """Replaces each squash commit by its pull request's own user-facing commits.

    ``commits`` are newest first, as ``git log`` lists them. Without ``fetch`` nothing is expanded.
    After an error other than 404 the API is not asked again: every later pull request keeps its
    squash subject, with the same reason.
    """
    listed: list[Commit] = []
    unexpanded: list[tuple[int, str]] = []
    broken: str | None = None
    for squash in reversed(commits):
        number = squash.pull_request
        if fetch is None or number is None:
            listed.append(squash)
            continue
        if broken is not None:
            listed.append(squash)
            unexpanded.append((number, broken))
            continue
        try:
            own = fetch(number)
        except ApiError as error:
            reason = str(error)
            if reason != "HTTP 404":
                broken = reason
            listed.append(squash)
            unexpanded.append((number, reason))
            continue
        shown = [commit for commit in own if group_of(commit) is not None]
        if not shown:
            listed.append(squash)  # left out too when its own type is left out
            continue
        listed.extend(shown)
        if squash.breaking and not any(commit.breaking for commit in shown):
            listed.append(squash)  # the breaking change is stated only on the squash commit
    return Expansion(listed, unexpanded)


# --- rendering ------------------------------------------------------------------------------------


def _scope(commit: Commit, group: str) -> str | None:
    scope = commit.scope
    if scope is None or NUMERIC_SCOPE.fullmatch(scope):
        return None
    # `fix(security)` already sits under Security: its scope would only repeat the heading.
    if (group, scope) == ("Security", "security"):
        return None
    return scope


def _link(commit: Commit, repo_url: str) -> str:
    if commit.pull_request is not None:
        return f"[#{commit.pull_request}]({repo_url}/pull/{commit.pull_request})"
    return f"[{commit.sha[:12]}]({repo_url}/commit/{commit.sha})"


def _text(commit: Commit, scope: str | None) -> str:
    description = commit.description[:1].upper() + commit.description[1:]
    return f"**{scope}:** {description}" if scope else description


def _note(unexpanded: Sequence[tuple[int, str]]) -> str:
    by_reason: dict[str, list[int]] = {}
    for number, reason in unexpanded:
        by_reason.setdefault(reason, []).append(number)
    parts = [
        f"{', '.join(f'#{number}' for number in numbers)} ({reason})"
        for reason, numbers in by_reason.items()
    ]
    return (
        "> **Note:** the GitHub API did not list the commits of "
        + "; ".join(parts)
        + ". Those pull requests are listed by their title only."
    )


def changes(
    commits: Sequence[Commit],
    repo_url: str,
    since: str | None,
    fetch: PullRequestCommits | None = None,
) -> str:
    """The grouped change list (``commits`` newest first, as ``git log`` lists them)."""
    expansion = expand(commits, fetch)
    # (group, shown scope, text) -> (first position, links); identical lines appear once.
    grouped: dict[str, dict[tuple[str | None, str], tuple[int, list[str]]]] = {
        name: {} for name in GROUPS
    }
    for index, commit in enumerate(expansion.commits):  # oldest first inside a scope
        group = group_of(commit)
        if group is None:
            continue
        scope = _scope(commit, group)
        key = (scope, _text(commit, scope))
        position, links = grouped[group].setdefault(key, (index, []))
        link = _link(commit, repo_url)
        if link not in links:
            links.append(link)
    lines = ["## Changes", ""]
    lines.append(f"Since {since}." if since else "Everything in the first release.")
    lines.append("")
    if expansion.unexpanded:
        lines += [_note(expansion.unexpanded), ""]
    if not any(grouped.values()):
        lines += ["No user-facing changes.", ""]
    for name in GROUPS:
        entries = sorted(
            grouped[name].items(),
            key=lambda item: (item[0][0] is None, item[0][0] or "", item[1][0]),
        )
        if not entries:
            continue
        lines += [f"### {name}", ""]
        lines += [f"- {text} ({', '.join(links)})" for (_, text), (_, links) in entries]
        lines.append("")
    return "\n".join(lines)


def highlights(commits: Sequence[Commit], repo_url: str) -> str:
    """The breaking, feature and security pull request titles, oldest first; empty if none."""
    lines = []
    for commit in reversed(commits):
        group = group_of(commit)
        if group is not None and group in HIGHLIGHT_GROUPS:
            mark = " (breaking)" if group == "Breaking changes" else ""
            lines.append(
                f"- {_text(commit, _scope(commit, group))}{mark} ({_link(commit, repo_url)})"
            )
    if not lines:
        return ""
    return "\n".join(["## Highlights", "", *lines, ""]) + "\n"


def promotion(candidate: str | None, repo_url: str) -> str:
    """The line that names the release candidate a stable release promotes."""
    if not candidate:
        return ""
    parsed = parse_tag(candidate)
    if parsed is None or parsed.stable:
        raise ValueError(f"not a release candidate tag: {candidate!r}")
    return (
        f"Promotes the release candidate [{candidate}]({repo_url}/releases/tag/{candidate}): "
        "the same commit and the same tested server images, so the changes below are the "
        "candidate's.\n\n"
    )


def python_version(version: str) -> str:
    """The PEP 440 form of a platform version (``1.2.0rc1`` for ``1.2.0-rc.1``)."""
    parsed = parse_tag(f"v{version}")
    if parsed is None:
        raise ValueError(f"not a release version: {version!r}")
    return parsed.python


def artifacts(version: str, repo: str, server_url: str) -> str:
    """Images, chart, SDK and CLI with install and verify commands, in a collapsed section."""
    owner = repo.split("/", 1)[0].lower()
    registry = f"ghcr.io/{owner}"
    lines = [
        "<details>",
        "<summary>Install and verify: images, Helm chart, Python SDK and CLI</summary>",
        "",
        "### Images and Helm chart",
        "",
        f"Every image and the chart carry the version `{version}`:",
        "",
    ]
    lines += [f"- `{registry}/contractum/{name}:{version}`" for name in COMPONENTS]
    lines.append(f"- Helm chart `oci://{registry}/charts/contractum`, version `{version}`")
    lines += [
        "",
        "Install or upgrade with:",
        "",
        "```bash",
        f"helm upgrade --install dc oci://{registry}/charts/contractum --version {version} \\",
        "  --namespace contractum --create-namespace -f values-prod.yaml",
        "```",
        "",
        "Verify an image and the chart archive attached to this release:",
        "",
        "```bash",
        f"gh attestation verify oci://{registry}/contractum/identity:{version} --repo {repo}",
        f"gh attestation verify contractum-{version}.tgz --repo {repo}",
        "```",
        "",
    ]
    py = python_version(version)
    wheel = f"contractum-{py}-py3-none-any.whl"
    url = f"{server_url.rstrip('/')}/{repo}/releases/download/v{version}/{wheel}"
    lines += [
        "### Python SDK and CLI",
        "",
        f"The `contractum` package `{py}` (Python 3.11 to 3.14) is attached to this release: "
        f"`{wheel}` and `contractum-{py}.tar.gz`. Install the CLI with:",
        "",
        "```bash",
        f"uv tool install {url}",
        f"pip install {url}",
        "```",
        "",
        f"CLI image for pipelines: `{registry}/contractum-cli:{version}`.",
        "",
        "Verify the downloads and the image:",
        "",
        "```bash",
        "sha256sum -c SHA256SUMS --ignore-missing",
        f"gh attestation verify {wheel} --repo {repo}",
        f"gh attestation verify oci://{registry}/contractum-cli:{version} --repo {repo}",
        "```",
        "",
        "</details>",
        "",
    ]
    return "\n".join(lines)


def notes(
    version: str,
    commits: Sequence[Commit],
    repo: str,
    server_url: str,
    since: str | None,
    fetch: PullRequestCommits | None = None,
    candidate: str | None = None,
) -> str:
    repo_url = f"{server_url.rstrip('/')}/{repo}"
    return (
        promotion(candidate, repo_url)
        + highlights(commits, repo_url)
        + changes(commits, repo_url, since, fetch)
        + "\n"
        + artifacts(version, repo, server_url)
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    parser.add_argument("--version", required=True, help="the release version, without the v")
    parser.add_argument("--to", required=True, help="the released commit")
    parser.add_argument("--since", default="", help="the previous stable tag (empty: first)")
    parser.add_argument("--repo", required=True, help="owner/name of the GitHub repository")
    parser.add_argument("--candidate", default="", help="the candidate tag a promotion releases")
    parser.add_argument("--server-url", default="https://github.com")
    parser.add_argument("--api-url", default="", help="the GitHub API (default: GITHUB_API_URL)")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args(argv)
    since = args.since or None
    head = git("rev-parse", "--verify", f"{args.to}^{{commit}}").strip()
    api_url = args.api_url or default_api_url(args.server_url)
    fetch = github_pull_request_commits(api_url, args.repo, os.environ.get("GITHUB_TOKEN"))
    text = notes(
        args.version,
        read_commits(since, head),
        args.repo,
        args.server_url,
        since,
        fetch=_warning(fetch),
        candidate=args.candidate or None,
    )
    if args.output is None:
        sys.stdout.write(text)
    else:
        args.output.write_text(text, encoding="utf-8")
    return 0


def _warning(fetch: PullRequestCommits) -> PullRequestCommits:
    """``fetch`` that also reports each failure in the run log (a warning annotation in Actions).

    The message is the ApiError text: a status code or a network reason, never a header.
    """
    prefix = "::warning::" if os.environ.get("GITHUB_ACTIONS") == "true" else ""

    def wrapped(number: int) -> list[Commit]:
        try:
            return fetch(number)
        except ApiError as error:
            print(
                f"{prefix}release notes: the commits of #{number} were not listed ({error}); "
                "the notes show its title",
                file=sys.stderr,
            )
            raise

    return wrapped


if __name__ == "__main__":
    sys.exit(main())
