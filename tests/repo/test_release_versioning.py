"""The platform version rules of the Release workflow (scripts/release/*.py).

Pure functions first (commit parsing, bump rules, candidate numbering, promotion, grouping), then
both scripts end to end against a throwaway git repository.
"""

from __future__ import annotations

import http.client
import importlib.util
import io
import os
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping
from email.message import Message
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.unit

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts" / "release"
REPO_URL = "https://github.com/acme/contractum"
FAKE_TOKEN = "t0ken-secret"


def _load(name: str, module_name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(module_name, SCRIPTS / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module while the file runs
    spec.loader.exec_module(module)
    return module


# Loaded under its own name first, so changelog.py's `from next_version import ...` reuses it.
nv = _load("next_version", "next_version")
cl = _load("changelog", "release_changelog")


def commit(subject: str, body: str = "", sha: str = "a" * 40) -> object:
    return nv.parse_commit(sha, subject, body)


def ver(text: str) -> object:
    version = nv.parse_tag(f"v{text}")
    assert version is not None, text
    return version


# --- commit parsing -------------------------------------------------------------------------------


def test_a_squash_subject_gives_type_scope_description_and_pull_request() -> None:
    parsed = commit("fix(ci): pace the ZAP scan (#33)")
    assert (parsed.type, parsed.scope, parsed.description) == ("fix", "ci", "pace the ZAP scan")
    assert parsed.pull_request == 33
    assert parsed.breaking is False


@pytest.mark.parametrize(
    ("subject", "body"),
    [
        ("feat(api)!: drop the v0 routes", ""),
        ("refactor!: new layout", ""),
        ("feat(api): new routes", "Details.\n\nBREAKING CHANGE: the v0 routes are gone"),
        ("fix: x", "BREAKING-CHANGE: y"),
        ("Rework everything", "BREAKING CHANGE: no conventional subject, still breaking"),
    ],
)
def test_breaking_changes_are_the_bang_or_the_footer(subject: str, body: str) -> None:
    assert commit(subject, body).breaking is True
    assert nv.bump_of(commit(subject, body)) is nv.Bump.MAJOR


def test_a_breaking_change_mentioned_in_prose_is_not_a_footer() -> None:
    assert commit("fix: x", "This avoids a BREAKING CHANGE: later.").breaking is False


@pytest.mark.parametrize(
    "subject",
    ["Update nats-py to 2.17.0 (#27)", "Initial public release", "fix:no space", "(scope): x"],
)
def test_a_subject_that_is_not_a_conventional_commit_has_no_type(subject: str) -> None:
    parsed = commit(subject)
    assert parsed.type is None
    assert nv.bump_of(parsed) is nv.Bump.NONE


def test_type_and_scope_are_case_insensitive() -> None:
    parsed = commit("Feat(UI): Dark mode")
    assert (parsed.type, parsed.scope) == ("feat", "ui")


# --- bump rules -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("subject", "bump"),
    [
        ("feat: x", "MINOR"),
        ("feat(sdk): x (#19)", "MINOR"),
        ("fix: x", "PATCH"),
        ("perf: x", "PATCH"),
        ("security: x", "PATCH"),
        ("refactor(core): x", "PATCH"),
        ("revert: feat: x", "PATCH"),
        ("build(deps): bump x", "PATCH"),
        ("chore(deps): bump x", "PATCH"),
        ("build: new base image", "NONE"),
        ("chore: tidy", "NONE"),
        ("docs: x", "NONE"),
        ("test: x", "NONE"),
        ("ci: x", "NONE"),
        ("style: x", "NONE"),
    ],
)
def test_bump_rules(subject: str, bump: str) -> None:
    assert nv.bump_of(commit(subject)) is nv.Bump[bump]


@pytest.mark.parametrize(
    ("previous", "subjects", "expected"),
    [
        ("1.2.3", ["fix: a", "docs: b"], "1.2.4"),
        ("1.2.3", ["fix: a", "feat: b"], "1.3.0"),
        ("1.2.3", ["feat: a", "fix!: b"], "2.0.0"),
        ("0.9.1", ["feat: a"], "0.10.0"),
        ("1.2.3", ["docs: a", "ci: b", "Merge things"], None),
        ("1.2.3", [], None),
    ],
)
def test_next_release_takes_the_largest_bump(
    previous: str, subjects: list[str], expected: str | None
) -> None:
    result = nv.next_release(ver(previous), [commit(s) for s in subjects])
    assert (result.text if result else None) == expected


def test_the_first_release_is_1_0_0_whatever_the_commits() -> None:
    assert nv.next_release(None, [commit("docs: only docs")]) == nv.Version(1, 0, 0)


# --- tags and candidates ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name", ["contractum-v0.1.0", "v1.2", "v01.2.3", "v1.2.3-rc.0", "v1.2.3-beta.1", "1.2.3", ""]
)
def test_only_vX_Y_Z_and_its_release_candidates_are_release_tags(name: str) -> None:
    assert nv.parse_tag(name) is None


def test_a_release_candidate_sorts_below_its_stable_version() -> None:
    ordered = sorted(
        [ver("1.2.0"), ver("1.2.0-rc.10"), ver("1.2.0-rc.2"), ver("1.1.9")], key=lambda v: v.key
    )
    assert [v.text for v in ordered] == ["1.1.9", "1.2.0-rc.2", "1.2.0-rc.10", "1.2.0"]
    assert nv.latest_stable(ordered) == ver("1.2.0")
    assert nv.latest_stable([ver("1.0.0-rc.1")]) is None


@pytest.mark.parametrize(
    ("text", "python"),
    [("1.2.0", "1.2.0"), ("1.2.0-rc.1", "1.2.0rc1"), ("10.0.3-rc.12", "10.0.3rc12")],
)
def test_the_sdk_takes_the_pep_440_form_of_the_version(text: str, python: str) -> None:
    assert ver(text).python == python
    assert cl.python_version(text) == python


def test_the_notes_refuse_a_version_that_is_not_a_release_version() -> None:
    with pytest.raises(ValueError, match="not a release version"):
        cl.python_version("1.2")


def test_the_candidate_number_is_one_above_the_highest_of_that_version() -> None:
    tags = [ver("1.3.0-rc.1"), ver("1.3.0-rc.3"), ver("1.4.0-rc.7"), ver("1.2.0")]
    assert nv.next_candidate(ver("1.3.0"), tags).text == "1.3.0-rc.4"
    assert nv.next_candidate(ver("2.0.0"), tags).text == "2.0.0-rc.1"


def test_pre_release_plans_the_next_candidate_of_the_head() -> None:
    tags = {ver("1.2.0"): "s" * 40, ver("1.3.0-rc.1"): "r" * 40}
    plan = nv.plan_pre_release(tags, "h" * 40, [commit("feat: a")])
    assert plan.outputs() == {
        "version": "1.3.0-rc.2",
        "python-version": "1.3.0rc2",
        "tag": "v1.3.0-rc.2",
        "sha": "h" * 40,
        "previous": "v1.2.0",
        "prerelease": "true",
        "candidate": "",
        "image-version": "1.3.0-rc.2",
    }


def test_pre_release_without_any_tag_is_the_first_candidate_of_1_0_0() -> None:
    plan = nv.plan_pre_release({}, "h" * 40, [commit("chore: start")])
    assert (plan.version.tag, plan.outputs()["previous"]) == ("v1.0.0-rc.1", "")


def test_pre_release_stops_when_nothing_releasable_landed() -> None:
    released = {ver("1.2.0"): "s" * 40}
    new_commits = [commit("docs: a")]
    with pytest.raises(nv.ReleaseStopError, match=r"nothing to release.*since v1\.2\.0"):
        nv.plan_pre_release(released, "h" * 40, new_commits)


def test_pre_release_stops_when_the_head_already_is_that_candidate() -> None:
    tags = {ver("1.2.0"): "s" * 40, ver("1.2.1-rc.1"): "h" * 40}
    new_commits = [commit("fix: a")]
    with pytest.raises(nv.ReleaseStopError, match=r"already the release candidate v1\.2\.1-rc\.1"):
        nv.plan_pre_release(tags, "h" * 40, new_commits)


def test_promote_releases_the_commit_of_the_newest_candidate() -> None:
    tags = {ver("1.2.0"): "s" * 40, ver("1.3.0-rc.1"): "1" * 40, ver("1.3.0-rc.2"): "2" * 40}
    plan = nv.plan_promote(tags)
    assert plan.outputs() == {
        "version": "1.3.0",
        "python-version": "1.3.0",
        "tag": "v1.3.0",
        "sha": "2" * 40,
        "previous": "v1.2.0",
        "prerelease": "false",
        "candidate": "v1.3.0-rc.2",
        "image-version": "1.3.0-rc.2",
    }


def test_promote_stops_without_a_candidate() -> None:
    released = {ver("1.2.0"): "s" * 40}
    with pytest.raises(nv.ReleaseStopError, match="no release candidate"):
        nv.plan_promote(released)


def test_promote_stops_when_the_newest_candidate_was_already_promoted() -> None:
    tags = {ver("1.3.0-rc.2"): "2" * 40, ver("1.3.0"): "2" * 40}
    with pytest.raises(nv.ReleaseStopError, match="already promoted"):
        nv.plan_promote(tags)


# --- changelog ------------------------------------------------------------------------------------


def test_the_changes_are_grouped_by_kind_and_sorted_by_scope() -> None:
    commits = [  # newest first, as git log lists them
        commit("docs: left out (#9)", sha="9" * 40),
        commit("Update nats-py (#8)", sha="8" * 40),
        commit("fix(security): token check (#7)", sha="7" * 40),
        commit("perf(contracts): faster list (#6)", sha="6" * 40),
        commit("fix(ui): button", sha="5" * 40),
        commit("fix(api): problem slug (#4)", sha="4" * 40),
        commit("feat: unscoped feature (#3)", sha="3" * 40),
        commit("feat(sdk): pull command (#2)", sha="2" * 40),
        commit("feat(api)!: drop v0 (#1)", sha="1" * 40),
    ]
    text = cl.changes(commits, REPO_URL, "v1.2.0")
    assert text.splitlines()[:3] == ["## Changes", "", "Since v1.2.0."]
    sections = [line for line in text.splitlines() if line.startswith("### ")]
    assert sections == [
        "### Breaking changes",
        "### Features",
        "### Fixes",
        "### Security",
        "### Performance",
        "### Other changes",
    ]
    assert f"- **api:** Drop v0 ([#1]({REPO_URL}/pull/1))" in text
    features = text.split("### Features")[1].split("###")[0]
    assert features.index("**sdk:** Pull command") < features.index("- Unscoped feature")
    fixes = text.split("### Fixes")[1].split("###")[0]
    assert fixes.index("**api:**") < fixes.index("**ui:**")
    assert f"- **ui:** Button ([{'5' * 12}]({REPO_URL}/commit/{'5' * 40}))" in fixes
    assert "- Token check ([#7]" in text.split("### Security")[1].split("###")[0]
    assert "- Update nats-py ([#8]" in text.split("### Other changes")[1]
    assert "left out" not in text


def test_a_release_with_only_left_out_commits_says_so() -> None:
    text = cl.changes([commit("ci: x"), commit("test: y")], REPO_URL, None)
    assert "Everything in the first release." in text
    assert "No user-facing changes." in text


def test_the_notes_name_every_image_the_chart_and_the_verification() -> None:
    text = cl.notes(
        "1.3.0", [commit("feat: a (#1)")], "Acme/contractum", "https://github.com/", None
    )
    for name in ("identity", "contracts", "validation", "audit", "mail", "api-docs", "ui"):
        assert f"`ghcr.io/acme/contractum/{name}:1.3.0`" in text
    assert "oci://ghcr.io/acme/charts/contractum --version 1.3.0" in text
    assert "gh attestation verify oci://ghcr.io/acme/contractum/identity:1.3.0" in text
    assert "https://github.com/Acme/contractum/pull/1" in text
    wheel = "https://github.com/Acme/contractum/releases/download/v1.3.0/contractum-1.3.0-py3-none-any.whl"
    assert f"uv tool install {wheel}" in text
    assert f"pip install {wheel}" in text
    assert "`ghcr.io/acme/contractum-cli:1.3.0`" in text
    assert "gh attestation verify contractum-1.3.0-py3-none-any.whl" in text
    assert "sha256sum -c SHA256SUMS --ignore-missing" in text


def test_the_notes_of_a_candidate_name_its_pep_440_wheel_and_its_cli_image() -> None:
    text = cl.notes("1.3.0-rc.2", [], "acme/contractum", "https://github.example", None)
    assert (
        "https://github.example/acme/contractum/releases/download/v1.3.0-rc.2/"
        "contractum-1.3.0rc2-py3-none-any.whl"
    ) in text
    assert "`contractum-1.3.0rc2.tar.gz`" in text
    assert "`ghcr.io/acme/contractum-cli:1.3.0-rc.2`" in text


# --- pull request expansion -----------------------------------------------------------------------


def _api_commit(subject: str, sha: str, body: str = "", parents: int = 1) -> dict[str, object]:
    message = f"{subject}\n\n{body}" if body else subject
    return {
        "sha": sha,
        "commit": {"message": message},
        "parents": [{"sha": "p" * 40}] * parents,
    }


class FakeApi:
    """A GitHub API with fixed pull request commit pages; records every request."""

    def __init__(
        self,
        pulls: dict[int, list[dict[str, object]]],
        fail: dict[int, str] | None = None,
    ) -> None:
        self.pulls = pulls
        self.fail = fail or {}
        self.requests: list[tuple[str, dict[str, str]]] = []

    def __call__(self, url: str, headers: Mapping[str, str]) -> object:
        self.requests.append((url, dict(headers)))
        path, _, query = url.partition("?")
        number = int(path.rsplit("/", 2)[-2])
        if number in self.fail:
            raise cl.ApiError(self.fail[number])
        params = dict(part.split("=") for part in query.split("&"))
        per_page, page = int(params["per_page"]), int(params["page"])
        items = self.pulls[number]
        return items[(page - 1) * per_page : page * per_page]


def _fetch(api: FakeApi, token: str | None = FAKE_TOKEN) -> object:
    return cl.github_pull_request_commits("https://api.example", "acme/contractum", token, api)


def test_a_squash_merged_pull_request_is_listed_by_its_own_commits() -> None:
    api = FakeApi(
        {
            56: [
                _api_commit("feat(16-01): list contracts in the tree", "1" * 40),
                _api_commit("test(16-01): pin the tree", "2" * 40),
                _api_commit("fix(ui): keep the name readable", "3" * 40),
                _api_commit("Merge branch 'main' into phase-16", "4" * 40, parents=2),
                _api_commit("docs: describe the tree", "5" * 40),
                _api_commit("perf(contracts): index contract by folder", "6" * 40),
            ]
        }
    )
    commits = [commit("feat(ui): folder tree with contracts (#56)", sha="f" * 40)]
    text = cl.changes(commits, REPO_URL, "v1.1.1", _fetch(api))
    link = f"[#56]({REPO_URL}/pull/56)"
    features = text.split("### Features")[1].split("###")[0]
    # A planning id is no scope; the squash title is not repeated among the details.
    assert f"- List contracts in the tree ({link})" in features
    assert "Folder tree with contracts" not in text
    assert f"- **ui:** Keep the name readable ({link})" in text.split("### Fixes")[1]
    assert f"- **contracts:** Index contract by folder ({link})" in text
    for left_out in ("Pin the tree", "Describe the tree", "Merge branch"):
        assert left_out not in text
    url, headers = api.requests[0]
    assert url == "https://api.example/repos/acme/contractum/pulls/56/commits?per_page=100&page=1"
    assert headers["Authorization"] == "Bearer t0ken-secret"
    assert headers["Accept"] == "application/vnd.github+json"


def test_without_a_token_the_api_is_asked_without_authorization() -> None:
    api = FakeApi({1: [_api_commit("fix: a", "1" * 40)]})
    cl.changes([commit("fix: a (#1)")], REPO_URL, None, _fetch(api, token=None))
    assert "Authorization" not in api.requests[0][1]


def test_every_page_of_a_long_pull_request_is_read() -> None:
    items = [_api_commit(f"fix(api): change {n}", f"{n:040d}") for n in range(130)]
    api = FakeApi({7: items})
    text = cl.changes([commit("fix(api): many changes (#7)")], REPO_URL, None, _fetch(api))
    assert [url.rsplit("page=", 1)[1] for url, _ in api.requests] == ["1", "2"]
    assert "Change 0 (" in text
    assert "Change 129 (" in text


def test_reading_stops_at_the_api_limit_of_250_commits() -> None:
    items = [_api_commit(f"fix: change {n}", f"{n:040d}") for n in range(300)]
    api = FakeApi({7: items})
    text = cl.changes([commit("fix: many (#7)")], REPO_URL, None, _fetch(api))
    assert len(api.requests) == 3
    assert "Change 299 (" in text
    assert "Change 300 (" not in text


def test_identical_lines_appear_once_with_every_link() -> None:
    api = FakeApi(
        {
            3: [
                _api_commit("fix(ui): clear the query cache", "1" * 40),
                _api_commit("fix(ui): clear the query cache", "2" * 40),
            ],
            4: [_api_commit("fix(ui): clear the query cache", "3" * 40)],
        }
    )
    commits = [commit("fix(ui): b (#4)", sha="b" * 40), commit("fix(ui): a (#3)", sha="a" * 40)]
    text = cl.changes(commits, REPO_URL, None, _fetch(api))
    expected = f"- **ui:** Clear the query cache ([#3]({REPO_URL}/pull/3), [#4]({REPO_URL}/pull/4))"
    assert expected in text
    assert text.count("Clear the query cache") == 1


def test_a_pull_request_of_left_out_commits_keeps_its_user_facing_title() -> None:
    api = FakeApi(
        {
            5: [_api_commit("test: pin it", "1" * 40), _api_commit("ci: run it", "2" * 40)],
            6: [_api_commit("docs: say it", "3" * 40)],
        }
    )
    commits = [commit("docs: only docs (#6)", sha="6" * 40), commit("fix(api): a fix (#5)")]
    text = cl.changes(commits, REPO_URL, None, _fetch(api))
    assert f"- **api:** A fix ([#5]({REPO_URL}/pull/5))" in text
    for left_out in ("Pin it", "Run it", "Only docs", "Say it"):
        assert left_out not in text


def test_a_breaking_title_is_kept_when_no_own_commit_says_so() -> None:
    api = FakeApi({8: [_api_commit("feat(api): new routes", "1" * 40)]})
    text = cl.changes(
        [commit("feat(api)!: replace the v0 routes (#8)")], REPO_URL, None, _fetch(api)
    )
    breaking = text.split("### Breaking changes")[1].split("###")[0]
    assert "**api:** Replace the v0 routes" in breaking
    assert "**api:** New routes" in text.split("### Features")[1]


def test_an_unreachable_api_falls_back_to_the_titles_with_a_visible_note() -> None:
    api = FakeApi({}, fail={2: "HTTP 403", 1: "HTTP 403"})
    commits = [commit("fix(ui): second (#2)", sha="2" * 40), commit("feat: first (#1)")]
    text = cl.changes(commits, REPO_URL, "v1.0.0", _fetch(api))
    assert (
        "> **Note:** the GitHub API did not list the commits of #1, #2 (HTTP 403). "
        "Those pull requests are listed by their title only."
    ) in text
    assert "- First ([#1]" in text
    assert "- **ui:** Second ([#2]" in text
    assert len(api.requests) == 1  # after a failure other than 404 the API is not asked again
    assert "t0ken-secret" not in text


def test_a_missing_pull_request_falls_back_alone() -> None:
    api = FakeApi({3: [_api_commit("fix: own commit", "1" * 40)]}, fail={9: "HTTP 404"})
    commits = [commit("fix: three (#3)", sha="3" * 40), commit("fix: nine (#9)")]
    text = cl.changes(commits, REPO_URL, None, _fetch(api))
    assert "commits of #9 (HTTP 404)" in text
    assert "- Own commit ([#3]" in text
    assert "Three" not in text


def test_a_malformed_api_answer_is_an_api_error() -> None:
    def transport(url: str, headers: Mapping[str, str]) -> object:
        return {"message": "rate limited"}

    fetch = cl.github_pull_request_commits(
        "https://api.example", "acme/contractum", None, transport
    )
    text = cl.changes([commit("fix: a (#1)")], REPO_URL, None, fetch)
    assert "commits of #1 (unexpected response)" in text


def test_the_urllib_transport_refuses_a_url_that_is_not_http() -> None:
    with pytest.raises(cl.ApiError, match="not http"):
        cl.urllib_transport("file:///etc/passwd", {})


def test_an_http_error_names_only_its_status(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(request: object, timeout: float) -> object:
        raise urllib.error.HTTPError("https://api.example/x", 401, "Unauthorized", Message(), None)

    monkeypatch.setattr(cl.urllib.request, "urlopen", refuse)
    with pytest.raises(cl.ApiError) as raised:
        cl.urllib_transport("https://api.example/x", {"Authorization": "Bearer t0ken-secret"})
    assert str(raised.value) == "HTTP 401"
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__


def test_the_token_is_not_carried_over_a_redirect(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[urllib.request.Request] = []

    class Response(io.BytesIO):
        def __enter__(self) -> Response:
            return self

        def __exit__(self, *exc: object) -> None:
            self.close()

    def answer(request: urllib.request.Request, timeout: float) -> Response:
        seen.append(request)
        return Response(b"[]")

    monkeypatch.setattr(cl.urllib.request, "urlopen", answer)
    headers = {"Authorization": f"Bearer {FAKE_TOKEN}", "Accept": "application/vnd.github+json"}
    assert cl.urllib_transport("https://api.example/x", headers) == []
    request = seen[0]
    assert request.unredirected_hdrs == {"Authorization": f"Bearer {FAKE_TOKEN}"}
    assert "Authorization" not in request.headers
    redirected = urllib.request.HTTPRedirectHandler().redirect_request(
        request, io.BytesIO(), 302, "Found", Message(), "https://elsewhere.example/x"
    )
    assert redirected is not None
    assert not redirected.has_header("Authorization")


def test_the_api_url_follows_the_server(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_API_URL", raising=False)
    assert cl.default_api_url("https://github.com/") == "https://api.github.com"
    assert cl.default_api_url("https://ghe.example") == "https://ghe.example/api/v3"
    monkeypatch.setenv("GITHUB_API_URL", "https://api.ghe.example")
    assert cl.default_api_url("https://ghe.example") == "https://api.ghe.example"


# --- highlights, promotion and layout -------------------------------------------------------------


def test_highlights_lead_with_the_feature_security_and_breaking_titles() -> None:
    commits = [
        commit("fix(core): request ids (#57)", sha="7" * 40),
        commit("security: refresh OS packages (#48)", sha="8" * 40),
        commit("feat(ui): folder tree with contracts (#56)", sha="6" * 40),
        commit("feat(api)!: drop v0 (#40)", sha="4" * 40),
    ]
    text = cl.notes("1.2.0", commits, "acme/contractum", "https://github.com", "v1.1.1")
    assert text.startswith("## Highlights\n")
    top = text.split("## Changes")[0]
    assert top.splitlines()[2:] == [
        f"- **api:** Drop v0 (breaking) ([#40]({REPO_URL}/pull/40))",
        f"- **ui:** Folder tree with contracts ([#56]({REPO_URL}/pull/56))",
        f"- Refresh OS packages ([#48]({REPO_URL}/pull/48))",
        "",
    ]
    assert "Request ids" not in top


def test_a_release_without_features_has_no_highlights() -> None:
    text = cl.notes("1.1.1", [commit("fix: a (#1)")], "acme/contractum", "https://github.com", None)
    assert "## Highlights" not in text
    assert text.startswith("## Changes\n")


def test_the_install_and_verify_boilerplate_is_collapsed_at_the_end() -> None:
    text = cl.notes(
        "1.2.0", [commit("feat: a (#1)")], "acme/contractum", "https://github.com", None
    )
    details = text.index("<details>")
    assert text.index("## Changes") < details
    assert text.index("ghcr.io/acme/contractum/identity:1.2.0") > details
    assert text.index("sha256sum -c SHA256SUMS") > details
    assert (
        "<summary>Install and verify: images, Helm chart, Python SDK and CLI</summary>\n\n" in text
    )
    assert text.rstrip().endswith("</details>")
    assert "\n## Images" not in text


def test_a_promotion_names_the_candidate_it_promotes() -> None:
    text = cl.notes(
        "1.2.0",
        [commit("feat: a (#1)")],
        "acme/contractum",
        "https://github.com",
        "v1.1.1",
        candidate="v1.2.0-rc.2",
    )
    assert text.startswith(
        f"Promotes the release candidate [v1.2.0-rc.2]({REPO_URL}/releases/tag/v1.2.0-rc.2): "
        "the same commit and the same tested server images"
    )
    assert "## Highlights" in text


@pytest.mark.parametrize("candidate", ["v1.2.0", "1.2.0-rc.1", "latest"])
def test_a_promotion_refuses_a_tag_that_is_not_a_candidate(candidate: str) -> None:
    with pytest.raises(ValueError, match="not a release candidate tag"):
        cl.promotion(candidate, REPO_URL)


# --- end to end against a git repository ----------------------------------------------------------


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    done = subprocess.run(  # noqa: S603 - fixed program, test-made arguments
        ["git", *args],  # noqa: S607 - git from PATH, as the release workflow runs it
        cwd=repo,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


def _run(script: str, repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    drop = {"GITHUB_ACTIONS", "GITHUB_TOKEN", "GITHUB_API_URL"}
    env = {k: v for k, v in os.environ.items() if k not in drop}
    env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
    return subprocess.run(  # noqa: S603 - this interpreter and a repository script
        [sys.executable, str(SCRIPTS / script), *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q", "-b", "main")
    for subject in ("chore: start", "feat: first feature (#1)"):
        _git(tmp_path, "commit", "-q", "--allow-empty", "-m", subject)
    return tmp_path


def _outputs(done: subprocess.CompletedProcess[str]) -> dict[str, str]:
    assert done.returncode == 0, done.stderr
    return dict(line.split("=", 1) for line in done.stdout.splitlines())


def test_the_scripts_walk_a_release_from_candidate_to_stable(repo: Path, tmp_path: Path) -> None:
    first = _outputs(_run("next_version.py", repo, "--mode", "pre-release"))
    assert (first["tag"], first["previous"]) == ("v1.0.0-rc.1", "")
    assert (first["candidate"], first["image-version"]) == ("", "1.0.0-rc.1")
    _git(repo, "tag", "-a", first["tag"], "-m", first["tag"], first["sha"])
    again = _run("next_version.py", repo, "--mode", "pre-release")
    assert again.returncode == 1
    assert "already the release candidate v1.0.0-rc.1" in again.stderr

    output = tmp_path / "github-output"
    promoted = _outputs(
        _run("next_version.py", repo, "--mode", "promote", "--github-output", str(output))
    )
    assert promoted == {
        "version": "1.0.0",
        "python-version": "1.0.0",
        "tag": "v1.0.0",
        "sha": first["sha"],
        "previous": "",
        "prerelease": "false",
        "candidate": "v1.0.0-rc.1",
        "image-version": "1.0.0-rc.1",
    }
    assert "tag=v1.0.0" in output.read_text(encoding="utf-8").splitlines()
    _git(repo, "tag", "v1.0.0", promoted["sha"])  # lightweight, as gh release create makes it
    assert "already promoted" in _run("next_version.py", repo, "--mode", "promote").stderr

    _git(repo, "commit", "-q", "--allow-empty", "-m", "docs: only docs")
    assert "nothing to release" in _run("next_version.py", repo, "--mode", "pre-release").stderr
    _git(repo, "commit", "-q", "--allow-empty", "-m", "fix(api): a fix (#2)")
    patch = _outputs(_run("next_version.py", repo, "--mode", "pre-release"))
    assert (patch["tag"], patch["previous"]) == ("v1.0.1-rc.1", "v1.0.0")

    notes = tmp_path / "notes.md"
    done = _run(
        "changelog.py",
        repo,
        "--version",
        patch["version"],
        "--to",
        patch["sha"],
        "--since",
        patch["previous"],
        "--repo",
        "acme/contractum",
        "--api-url",
        "http://127.0.0.1:9",  # nothing listens: the notes fall back to the titles
        "--output",
        str(notes),
    )
    assert done.returncode == 0, done.stderr
    assert "the commits of #2 were not listed" in done.stderr
    text = notes.read_text(encoding="utf-8")
    assert "> **Note:** the GitHub API did not list the commits of #2 (not reachable:" in text
    assert "**api:** A fix ([#2](https://github.com/acme/contractum/pull/2))" in text
    assert "First feature" not in text  # released in v1.0.0
    assert "ghcr.io/acme/contractum/ui:1.0.1-rc.1" in text
    assert "/releases/download/v1.0.1-rc.1/contractum-1.0.1rc1-py3-none-any.whl" in text


def test_a_token_is_never_sent_over_plain_http(monkeypatch: pytest.MonkeyPatch) -> None:
    def never(request: object, timeout: float) -> object:
        raise AssertionError("no request may be made")

    monkeypatch.setattr(cl.urllib.request, "urlopen", never)
    with pytest.raises(cl.ApiError, match="not https"):
        cl.urllib_transport("http://api.example/x", {"Authorization": f"Bearer {FAKE_TOKEN}"})


def test_a_response_cut_short_becomes_an_api_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class Truncated(io.BytesIO):
        def __enter__(self) -> Truncated:
            return self

        def __exit__(self, *exc: object) -> None:
            self.close()

        def read(self, *args: object) -> bytes:
            raise http.client.IncompleteRead(b"[", 10)

    monkeypatch.setattr(cl.urllib.request, "urlopen", lambda request, timeout: Truncated())
    with pytest.raises(cl.ApiError) as raised:
        cl.urllib_transport("https://api.example/x", {})
    assert str(raised.value) == "IncompleteRead"
