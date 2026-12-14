import json
import pytest

from scripts.new_engine_release_review import SOURCES, check_engine, plan, record_reviews


def release(version):
    return {"releases": {version: [{"yanked": False, "packagetype": "bdist_wheel",
                                   "digests": {"sha256": "a" * 64}}]}}


def test_watch_covers_every_planned_engine_and_component():
    assert set(SOURCES) == {"pyLoad", "Streamlink", "N_m3u8DL-RE", "cobalt",
                            "BBDown", "musicdl", "ddddocr", "Telegram"}
    rows = plan("", "", lambda _: pytest.fail("unintegrated engine contacted upstream"))
    assert all(r["outcome"] == "not_integrated" for r in rows)


def test_prerelease_current_pin_and_stable_candidate():
    row = check_engine("pyLoad", "pyload-ng==0.5.0b3.dev102", "",
                       lambda _: release("0.5.0"))
    assert row["review_required"] and row["candidate"] == "0.5.0"


def test_binary_actual_install_pin_and_no_prerelease():
    docker = "ARG BBDOWN_VERSION=v1.2.3\n"
    row = check_engine("BBDown", "", docker, lambda _: [{
        "draft": False, "prerelease": False, "tag_name": "v1.3.0"}])
    assert row["review_required"]
    only_pre = check_engine("BBDown", "", docker, lambda _: [{
        "draft": False, "prerelease": True, "tag_name": "v1.3.0-rc1"}])
    assert only_pre["outcome"] == "no_eligible_stable_release"
    assert not only_pre["review_required"]
    rows = plan("", docker, lambda _: {"draft": True})
    assert next(r for r in rows if r["engine"] == "BBDown")["outcome"] == "discovery_failed"


def test_dedup_even_closed_review_and_never_promote():
    row = check_engine("musicdl", "musicdl==2.0.0", "", lambda _: release("2.1.0"))
    calls = []
    def existing(args, **kwargs):
        calls.append(args)
        return json.dumps([[], [{"number": 1, "state": "closed", "title": "engine-update-blocked: musicdl 2.1.0"}]])
    record_reviews([row], "https://github.com/example/run", gh=existing)
    assert len(calls) == 1 and "--paginate" in calls[0] and "state=all" in calls[0][-1]
    def missing(args, **kwargs):
        calls.append(args)
        return "[[]]" if args[1] == "api" else ""
    calls.clear()
    record_reviews([row], "https://github.com/example/run", gh=missing)
    assert len(calls) == 2 and calls[1][:3] == ["gh", "issue", "create"]
    assert "license/activation" in calls[1][-1]
    assert "Never merge or release" in calls[1][-1]


def test_pyload_prerelease_only_is_not_a_downgrade_or_discovery_failure():
    row = check_engine("pyLoad", "pyload-ng==0.5.0b3.dev102", "",
                       lambda _: release("0.5.0b4"))
    assert row["outcome"] == "no_eligible_stable_artifact"
    assert not row["review_required"]


def test_equivalent_version_on_later_page_prevents_duplicate():
    row = check_engine("BBDown", "", "ARG BBDOWN_VERSION=v1.2.3\n", lambda _: [{
        "draft": False, "prerelease": False, "tag_name": "v1.3.0"}])
    calls = []
    def gh(args, **kwargs):
        calls.append(args)
        return json.dumps([
            [{"title": f"Unrelated {i}"} for i in range(100)],
            [{"title": "engine-update-blocked: BBDown 1.3", "state": "closed"}],
        ])
    record_reviews([row], "", gh=gh)
    assert len(calls) == 1


def test_pr_title_does_not_suppress_review_and_same_batch_deduplicates():
    row = check_engine("musicdl", "musicdl==2.0.0", "", lambda _: release("2.1.0"))
    calls = []
    def gh(args, **kwargs):
        calls.append(args)
        if args[1] == "api":
            return json.dumps([[{"title": "engine-update-blocked: musicdl 2.1.0",
                                 "pull_request": {}}]])
        return ""
    record_reviews([row, row], "", gh=gh)
    assert len(calls) == 2
    assert calls[1][:3] == ["gh", "issue", "create"]


@pytest.mark.parametrize("payload", ["null", "[]", "[{}]", "[[{}]]", "not-json"])
def test_malformed_ledger_fails_closed_before_issue_creation(payload):
    row = check_engine("musicdl", "musicdl==2.0.0", "", lambda _: release("2.1.0"))
    calls = []
    def gh(args, **kwargs):
        calls.append(args)
        return payload
    with pytest.raises(ValueError):
        record_reviews([row], "", gh=gh)
    assert len(calls) == 1


def test_no_candidates_does_not_fetch_ledger():
    record_reviews([{"review_required": False}], "", gh=lambda *a, **k: pytest.fail("unexpected request"))


def github_release(tag, *, draft=False, prerelease=False):
    return {"draft": draft, "prerelease": prerelease, "tag_name": tag}


def test_misflagged_beta_skipped_and_highest_stable_selected_across_pages(monkeypatch):
    from scripts import new_engine_release_review as review
    monkeypatch.setattr(review, "GITHUB_PAGE_SIZE", 3)
    pages = [
        [github_release("v3.0.0-beta"), github_release("v9.0.0", draft=True),
         github_release("v1.4.0")],
        [github_release("v2.0.0"), github_release("v8.0.0", prerelease=True),
         github_release("v4.0.0.dev1")],
        [github_release("v1.9.0")],
    ]
    calls = []
    def reader(url):
        calls.append(url)
        return pages[len(calls)-1]
    row = check_engine("N_m3u8DL-RE", "", "ARG N_M3U8DL_RE_VERSION=v1.3.0\n", reader)
    assert row["candidate"] == "v2.0.0" and row["review_required"]
    assert [u.rsplit("=", 1)[1] for u in calls] == ["1", "2", "3"]
    assert all("/releases?per_page=3&page=" in u for u in calls)


def test_bare_legacy_prerelease_tag_is_skipped_but_unknown_scheme_still_fails_closed():
    docker = "ARG BBDOWN_VERSION=1.5.0\n"
    releases = [github_release("1.6.3"), github_release("rc3")]
    row = check_engine("BBDown", "", docker, lambda _: releases)
    assert row["candidate"] == "1.6.3" and row["review_required"]

    rows = [github_release("1.6.3"), github_release("future-channel")]
    failed = next(r for r in plan("", docker, lambda _: rows)
                  if r["engine"] == "BBDown")
    assert failed["outcome"] == "discovery_failed"


@pytest.mark.parametrize("rows", [[], [github_release("v0.6.0-beta"), github_release("v0.5.1-beta")]])
def test_empty_or_beta_only_github_listing_is_not_discovery_failure(rows):
    row = check_engine("N_m3u8DL-RE", "", "ARG N_M3U8DL_RE_VERSION=v0.5.1-beta\n", lambda _: rows)
    assert row["outcome"] == "no_eligible_stable_release"
    assert row["candidate"] is None and not row["review_required"]


def test_incomplete_github_release_history_fails_closed(monkeypatch):
    from scripts import new_engine_release_review as review
    monkeypatch.setattr(review, "GITHUB_PAGE_SIZE", 1)
    monkeypatch.setattr(review, "GITHUB_MAX_PAGES", 2)
    row = next(r for r in plan("", "ARG BBDOWN_VERSION=v1.0\n",
                              lambda _: [github_release("v2.0")])
               if r["engine"] == "BBDown")
    assert row["outcome"] == "discovery_failed" and not row["review_required"]


@pytest.mark.parametrize("rows", [
    [{}], [github_release("not-version")], [github_release("v1.0-custom")],
    [{"draft": 0, "prerelease": False, "tag_name": "v2.0"}],
])
def test_malformed_github_entry_fails_closed(rows):
    row = next(r for r in plan("", "ARG BBDOWN_VERSION=v1.0\n", lambda _: rows)
               if r["engine"] == "BBDown")
    assert row["outcome"] == "discovery_failed" and not row["review_required"]


def test_separate_candidate_uses_actual_pin_and_stable_only_review(tmp_path):
    from scripts.fetch_pyload_candidate import VERSION
    from scripts.new_engine_release_review import candidate_install_pins
    docker = "ARG COBALT_VERSION=11.7.1\nFROM runtime AS cobalt-runtime\nFROM runtime AS production\n"
    (tmp_path / "Dockerfile.pyload-candidate").write_text(
        "COPY scripts/fetch_pyload_candidate.py /tmp/fetch_pyload_candidate.py\n")
    pins = candidate_install_pins(tmp_path, docker)
    assert pins == {"pyLoad": VERSION, "cobalt": "11.7.1"}

    def reader(url):
        if "pypi.org" in url:
            return release("0.5.0")
        return [github_release("v11.8.0"), github_release("v12.0.0-beta")]
    rows = {r["engine"]: r for r in plan("", docker, reader, candidate_pins=pins)}
    assert rows["pyLoad"]["current"] == VERSION
    assert rows["pyLoad"]["candidate"] == "0.5.0"
    assert rows["cobalt"]["candidate"] == "v11.8.0"
    for engine in ("pyLoad", "cobalt"):
        assert rows[engine]["integration_scope"] == "candidate_only"
        assert rows[engine]["review_required"]
    assert rows["musicdl"]["integration_scope"] == "not_integrated"


def test_production_pin_precedes_separate_pyload_candidate():
    row = check_engine("pyLoad", "pyload-ng==0.5.0", "", lambda _: release("0.5.1"),
                       candidate_pin="0.5.0b3.dev102")
    assert row["current"] == "0.5.0"
    assert row["integration_scope"] == "production"


def test_candidate_watch_refuses_installer_drift(tmp_path):
    from scripts.new_engine_release_review import candidate_install_pins
    (tmp_path / "Dockerfile.pyload-candidate").write_text("RUN pip install pyload-ng\n")
    with pytest.raises(ValueError, match="installer changed"):
        candidate_install_pins(tmp_path, "")


def test_ocr_candidate_watch_uses_hash_verified_install_pin(tmp_path):
    from scripts.lock_ddddocr_candidate import ROOT_VERSION
    from scripts.new_engine_release_review import candidate_install_pins
    candidate = tmp_path / "Dockerfile.ddddocr-candidate"
    candidate.write_text(
        "COPY scripts/lock_ddddocr_candidate.py .\n"
        f"RUN pip download ddddocr=={ROOT_VERSION} && "
        "python lock_ddddocr_candidate.py /wheels\n"
    )
    pins = candidate_install_pins(tmp_path, "")
    assert pins == {"ddddocr": ROOT_VERSION}
    row = check_engine("ddddocr", "", "", lambda _: release("99.0"),
                       candidate_pin=pins["ddddocr"])
    assert row["integration_scope"] == "candidate_only"
    assert row["current"] == ROOT_VERSION and row["review_required"]
    row = check_engine("ddddocr", "ddddocr==2.0", "", lambda _: release("99.0"),
                       candidate_pin=pins["ddddocr"])
    assert row["current"] == "2.0" and row["integration_scope"] == "production"
    candidate.write_text(candidate.read_text().replace(ROOT_VERSION, "0.0"))
    with pytest.raises(ValueError, match="installer changed"):
        candidate_install_pins(tmp_path, "")
