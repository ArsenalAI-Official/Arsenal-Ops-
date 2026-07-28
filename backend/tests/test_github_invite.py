"""Tests for credential resolution and the invitation audit trail.

Two things are being pinned down here:

1. **Credential precedence** — App installation token beats a per-project PAT
   beats GITHUB_TOKEN, and a broken App falls back rather than hard-failing.
   Getting this wrong either strands projects that have a working credential or
   keeps using the legacy plaintext token when a better one exists.

2. **Invite idempotency and error surfacing** — the old endpoint reported
   `sent_count: 0  # TODO`, so pressing Invite twice was unsafe. A second press
   must now be able to say "already invited" and a failure must keep its reason.

Run with:
    cd backend && python -m pytest tests/test_github_invite.py -v
"""

from __future__ import annotations

import pytest

from models.activity_log import ActivityLog
from models.developer import Developer
from models.github_installation import GitHubInstallation
from models.github_invitation import (
    INVITE_ALREADY_MEMBER,
    INVITE_FAILED,
    INVITE_PENDING,
    INVITE_REVOKED,
    GitHubInvitation,
)
from services.github_credentials import (
    SOURCE_APP,
    SOURCE_ENV,
    SOURCE_NONE,
    SOURCE_PROJECT_PAT,
    ResolvedCredential,
    installation_for_repo,
    owner_of,
    resolve_service,
)
from services.github_invite import invitation_summary, invite_developers, revoke_invitation
from services.github_service import GitHubService
from tests.conftest import seed_project

REPO = "ArsenalAI-Official/Arsenal-Ops-"


def _install(db, login: str = "ArsenalAI-Official", *, suspended=None) -> GitHubInstallation:
    row = GitHubInstallation(
        installation_id=4242,
        account_login=login,
        account_id=1,
        account_type="Organization",
        repository_selection="all",
        suspended_at=suspended,
    )
    db.add(row)
    db.commit()
    return row


def _dev(db, name: str, username: str | None) -> Developer:
    developer = Developer(
        name=name,
        email=f"{name.lower().replace(' ', '.')}@arsenalai.com",
        github_username=username,
    )
    db.add(developer)
    db.commit()
    db.refresh(developer)
    return developer


class _FakeService(GitHubService):
    """A real GitHubService with `send_invitation` scripted and no network.

    Subclassing rather than duck-typing so the tests can be wrapped in a real
    `ResolvedCredential` — which means the dataclass's own `is_configured` /
    `uses_app` logic is under test too, instead of a reimplementation of it.
    """

    def __init__(self, outcomes: list[dict]):
        super().__init__(token="fake-token")
        self._outcomes = list(outcomes)
        self.sent: list[tuple[str, str, str]] = []

    def send_invitation(
        self, repo_name: str, github_username: str, role: str = "direct_member"
    ) -> dict:
        self.sent.append((repo_name, github_username, role))
        return self._outcomes.pop(0) if self._outcomes else {"success": True, "message": "ok"}


def _credential(outcomes: list[dict], source: str = SOURCE_APP) -> ResolvedCredential:
    """A ResolvedCredential backed by a scripted service."""
    return ResolvedCredential(service=_FakeService(outcomes), source=source)


# --------------------------------------------------------------------- owner_of


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("org/repo", "org"),
        ("ArsenalAI-Official/Arsenal-Ops-", "ArsenalAI-Official"),
        ("noslash", None),
        ("", None),
        (None, None),
        ("/repo", None),
    ],
)
def test_owner_of(value, expected):
    assert owner_of(value) == expected


# ------------------------------------------------------- installation lookup


def test_installation_is_found_by_repo_owner(db):
    _install(db)
    assert installation_for_repo(db, REPO) is not None


def test_installation_for_a_different_owner_is_not_matched(db):
    _install(db, login="SomeoneElse")
    assert installation_for_repo(db, REPO) is None


def test_a_suspended_installation_is_not_returned(db):
    """Suspended installs still emit webhooks but cannot mint tokens."""
    from time_utils import utcnow

    _install(db, suspended=utcnow())
    assert installation_for_repo(db, REPO) is None


# --------------------------------------------------------- credential precedence


def test_app_token_wins_over_a_project_pat(db, monkeypatch):
    _install(db)
    monkeypatch.setattr("services.github_credentials.github_app_auth.is_configured", lambda: True)
    monkeypatch.setattr(
        "services.github_credentials.github_app_auth.token_provider",
        lambda installation_id: lambda: "ghs_installation_token",
    )

    resolved = resolve_service(db, REPO, "ghp_legacy_pat")
    assert resolved.source == SOURCE_APP
    assert resolved.uses_app
    assert resolved.installation_id == 4242
    assert resolved.service.headers["Authorization"] == "Bearer ghs_installation_token"


def test_a_broken_app_falls_back_to_the_project_pat(db, monkeypatch):
    """A misconfigured App must not strand a project with a working token."""
    from services.github_app import GitHubAppError

    _install(db)
    monkeypatch.setattr("services.github_credentials.github_app_auth.is_configured", lambda: True)

    def exploding_provider(installation_id):
        def provider():
            raise GitHubAppError("bad key")

        return provider

    monkeypatch.setattr(
        "services.github_credentials.github_app_auth.token_provider", exploding_provider
    )

    resolved = resolve_service(db, REPO, "ghp_legacy_pat")
    assert resolved.source == SOURCE_PROJECT_PAT
    assert resolved.is_configured


def test_project_pat_wins_over_the_env_token(db, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "env_token")
    monkeypatch.setattr("services.github_credentials.github_app_auth.is_configured", lambda: False)

    resolved = resolve_service(db, REPO, "ghp_project")
    assert resolved.source == SOURCE_PROJECT_PAT
    assert resolved.service.headers["Authorization"] == "Bearer ghp_project"


def test_env_token_is_the_last_resort(db, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "env_token")
    monkeypatch.setattr("services.github_credentials.github_app_auth.is_configured", lambda: False)

    resolved = resolve_service(db, REPO, None)
    assert resolved.source == SOURCE_ENV


def test_no_credential_reports_unconfigured_without_raising(db, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr("services.github_credentials.github_app_auth.is_configured", lambda: False)

    resolved = resolve_service(db, REPO, None)
    assert resolved.source == SOURCE_NONE
    assert not resolved.is_configured


def test_app_is_skipped_when_no_installation_covers_the_repo(db, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "env_token")
    monkeypatch.setattr("services.github_credentials.github_app_auth.is_configured", lambda: True)
    resolved = resolve_service(db, "OtherOrg/repo", None)
    assert resolved.source == SOURCE_ENV


# ----------------------------------------------------------------- invitations


def test_invites_are_recorded_as_pending(db):
    project = seed_project(db, name="Invites", num_developers=0)
    developer = _dev(db, "Octo Dev", "octodev")
    credential = _credential([{"success": True, "message": "Invitation sent to octodev"}])

    result = invite_developers(
        db,
        project_id=project.id,
        repo_full_name=REPO,
        developers=[developer],
        credential=credential,
    )

    assert result["successful"] == 1
    row = db.query(GitHubInvitation).one()
    assert row.status == INVITE_PENDING
    assert row.credential_source == SOURCE_APP


def test_an_existing_collaborator_is_recorded_distinctly(db):
    project = seed_project(db, name="Existing", num_developers=0)
    developer = _dev(db, "Octo Dev", "octodev")
    credential = _credential(
        [{"success": True, "message": "octodev is already a collaborator on " + REPO}]
    )

    invite_developers(
        db,
        project_id=project.id,
        repo_full_name=REPO,
        developers=[developer],
        credential=credential,
    )
    assert db.query(GitHubInvitation).one().status == INVITE_ALREADY_MEMBER


def test_a_failure_keeps_its_reason(db):
    project = seed_project(db, name="Failing", num_developers=0)
    developer = _dev(db, "Ghost Dev", "ghostdev")
    credential = _credential([{"success": False, "message": "User ghostdev may not exist"}])

    result = invite_developers(
        db,
        project_id=project.id,
        repo_full_name=REPO,
        developers=[developer],
        credential=credential,
    )

    assert result["failed"] == 1
    row = db.query(GitHubInvitation).one()
    assert row.status == INVITE_FAILED
    assert "may not exist" in row.error


def test_reinviting_updates_the_same_row(db):
    """One row per (project, username) — the table answers "current state"."""
    project = seed_project(db, name="Reinvite", num_developers=0)
    developer = _dev(db, "Octo Dev", "octodev")

    invite_developers(
        db,
        project_id=project.id,
        repo_full_name=REPO,
        developers=[developer],
        credential=_credential([{"success": False, "message": "transient failure"}]),
    )
    invite_developers(
        db,
        project_id=project.id,
        repo_full_name=REPO,
        developers=[developer],
        credential=_credential([{"success": True, "message": "Invitation sent"}]),
    )

    row = db.query(GitHubInvitation).one()
    assert row.status == INVITE_PENDING
    assert row.error is None, "a later success must clear the stale error"


def test_developers_without_a_username_are_not_counted_as_failures(db):
    """That is an Arsenal data gap, not a GitHub error."""
    project = seed_project(db, name="Unlinked", num_developers=0)
    linked = _dev(db, "Linked Dev", "linkeddev")
    unlinked = _dev(db, "Unlinked Dev", None)

    result = invite_developers(
        db,
        project_id=project.id,
        repo_full_name=REPO,
        developers=[linked, unlinked],
        credential=_credential([{"success": True, "message": "Invitation sent"}]),
    )

    assert result["total"] == 1
    assert result["failed"] == 0
    assert [d["name"] for d in result["developers_without_github"]] == ["Unlinked Dev"]


def test_invite_writes_an_activity_log_entry(db):
    project = seed_project(db, name="Audited", num_developers=0)
    developer = _dev(db, "Octo Dev", "octodev")

    invite_developers(
        db,
        project_id=project.id,
        repo_full_name=REPO,
        developers=[developer],
        credential=_credential([{"success": True, "message": "Invitation sent"}]),
        actor_user_id=None,
    )

    entry = db.query(ActivityLog).filter_by(action="github_invitations_sent").one()
    assert entry.project_id == project.id
    assert entry.details["successful"] == 1
    assert entry.details["credential_source"] == SOURCE_APP


def test_an_unconfigured_credential_short_circuits(db):
    project = seed_project(db, name="NoCreds", num_developers=0)
    developer = _dev(db, "Octo Dev", "octodev")
    # Hold the fake directly: ResolvedCredential.service is typed GitHubService,
    # which has no `sent` attribute to assert against.
    service = _FakeService([])
    credential = ResolvedCredential(service=service, source=SOURCE_NONE)

    result = invite_developers(
        db,
        project_id=project.id,
        repo_full_name=REPO,
        developers=[developer],
        credential=credential,
    )

    assert result["success"] is False
    assert service.sent == [], "must not call GitHub without a credential"
    assert db.query(GitHubInvitation).count() == 0


# -------------------------------------------------------------------- summary


def test_invitation_summary_counts_by_status(db):
    project = seed_project(db, name="Summary", num_developers=0)
    alpha = _dev(db, "Alpha Dev", "alphadev")
    beta = _dev(db, "Beta Dev", "betadev")

    invite_developers(
        db,
        project_id=project.id,
        repo_full_name=REPO,
        developers=[alpha, beta],
        credential=_credential(
            [
                {"success": True, "message": "Invitation sent"},
                {"success": False, "message": "nope"},
            ]
        ),
    )

    summary = invitation_summary(db, project.id)
    assert summary["total"] == 2
    assert summary["pending"] == 1
    assert summary["by_status"][INVITE_FAILED] == 1


def test_invitation_summary_is_empty_for_a_fresh_project(db):
    project = seed_project(db, name="Fresh", num_developers=0)
    summary = invitation_summary(db, project.id)
    assert summary == {"total": 0, "by_status": {}, "pending": 0, "invitations": []}


# ------------------------------------------------------------------ revocation


def test_only_pending_invitations_can_be_revoked(db):
    project = seed_project(db, name="Revoke", num_developers=0)
    row = GitHubInvitation(
        project_id=project.id,
        github_username="octodev",
        repo_full_name=REPO,
        status=INVITE_ALREADY_MEMBER,
    )
    db.add(row)
    db.commit()

    result = revoke_invitation(db, invitation=row, credential=_credential([]))
    assert result["success"] is False
    assert "pending" in result["message"]


def test_revoking_without_a_github_id_marks_it_locally(db):
    """GitHub only issues an invitation id on a 201; nothing to DELETE."""
    project = seed_project(db, name="LocalRevoke", num_developers=0)
    row = GitHubInvitation(
        project_id=project.id,
        github_username="octodev",
        repo_full_name=REPO,
        status=INVITE_PENDING,
        github_invitation_id=None,
    )
    db.add(row)
    db.commit()

    result = revoke_invitation(db, invitation=row, credential=_credential([]))
    assert result["success"] is True
    assert row.status == INVITE_REVOKED


# ------------------------------------------------------- retention sweep


def _delivery(db, *, delivery_id: str, status: str, age_days: int, payload: dict | None = None):
    from datetime import timedelta

    from models.github_webhook_event import GitHubWebhookEvent
    from time_utils import utcnow

    row = GitHubWebhookEvent(
        delivery_id=delivery_id,
        event="push",
        status=status,
        payload=payload if payload is not None else {"commits": [{"id": "a" * 40}]},
        received_at=utcnow() - timedelta(days=age_days),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def test_old_terminal_payloads_are_pruned_but_rows_survive(db):
    """The audit trail is the point — drop the payload, keep the metadata."""
    from models.github_webhook_event import STATUS_PROCESSED, GitHubWebhookEvent
    from services.github_retention import prune_webhook_payloads

    old = _delivery(db, delivery_id="r-old", status=STATUS_PROCESSED, age_days=120)

    result = prune_webhook_payloads(db, days=90, failed_days=180)

    assert result["pruned"] == 1
    db.refresh(old)
    assert old.payload == {}
    assert db.query(GitHubWebhookEvent).filter_by(delivery_id="r-old").count() == 1
    assert old.status == STATUS_PROCESSED, "metadata must be untouched"


def test_recent_payloads_are_kept(db):
    from models.github_webhook_event import STATUS_PROCESSED
    from services.github_retention import prune_webhook_payloads

    recent = _delivery(db, delivery_id="r-new", status=STATUS_PROCESSED, age_days=10)
    assert prune_webhook_payloads(db, days=90, failed_days=180)["pruned"] == 0
    db.refresh(recent)
    assert recent.payload != {}


def test_failed_payloads_get_a_longer_window(db):
    """A failed delivery is the one you actually want to replay later."""
    from models.github_webhook_event import STATUS_FAILED, STATUS_PROCESSED
    from services.github_retention import prune_webhook_payloads

    failed = _delivery(db, delivery_id="r-failed", status=STATUS_FAILED, age_days=120)
    ok = _delivery(db, delivery_id="r-ok", status=STATUS_PROCESSED, age_days=120)

    assert prune_webhook_payloads(db, days=90, failed_days=180)["pruned"] == 1
    db.refresh(failed)
    db.refresh(ok)
    assert failed.payload != {}, "failed delivery pruned too early"
    assert ok.payload == {}


def test_received_deliveries_are_never_pruned(db):
    """`received` means processing never completed — the payload is all we have."""
    from models.github_webhook_event import STATUS_RECEIVED
    from services.github_retention import prune_webhook_payloads

    stranded = _delivery(db, delivery_id="r-stranded", status=STATUS_RECEIVED, age_days=999)
    assert prune_webhook_payloads(db, days=1, failed_days=1)["pruned"] == 0
    db.refresh(stranded)
    assert stranded.payload != {}


def test_dry_run_writes_nothing(db):
    from models.github_webhook_event import STATUS_PROCESSED
    from services.github_retention import prune_webhook_payloads

    old = _delivery(db, delivery_id="r-dry", status=STATUS_PROCESSED, age_days=120)
    result = prune_webhook_payloads(db, days=90, failed_days=180, dry_run=True)

    assert result["would_prune"] == 1
    assert result["pruned"] == 0
    db.refresh(old)
    assert old.payload != {}


def test_a_second_sweep_is_a_noop(db):
    """Already-pruned rows must not be rewritten on every run."""
    from models.github_webhook_event import STATUS_PROCESSED
    from services.github_retention import prune_webhook_payloads

    _delivery(db, delivery_id="r-twice", status=STATUS_PROCESSED, age_days=120)
    assert prune_webhook_payloads(db, days=90, failed_days=180)["pruned"] == 1
    assert prune_webhook_payloads(db, days=90, failed_days=180)["pruned"] == 0


def test_retention_windows_come_from_the_environment(monkeypatch):
    from services.github_retention import failed_retention_days, retention_days

    monkeypatch.setenv("GITHUB_PAYLOAD_RETENTION_DAYS", "30")
    monkeypatch.setenv("GITHUB_FAILED_PAYLOAD_RETENTION_DAYS", "60")
    assert retention_days() == 30
    assert failed_retention_days() == 60


@pytest.mark.parametrize("bad", ["not-a-number", "0", "-5"])
def test_a_nonsense_retention_window_falls_back_to_the_default(monkeypatch, bad):
    """A typo in env must not silently prune everything."""
    from services.github_retention import DEFAULT_RETENTION_DAYS, retention_days

    monkeypatch.setenv("GITHUB_PAYLOAD_RETENTION_DAYS", bad)
    assert retention_days() == DEFAULT_RETENTION_DAYS


def test_pruning_records_when_it_happened(db):
    """The marker is both the skip-guard and the forensic record."""
    from models.github_webhook_event import STATUS_PROCESSED
    from services.github_retention import prune_webhook_payloads

    row = _delivery(db, delivery_id="r-marked", status=STATUS_PROCESSED, age_days=120)
    assert row.payload_pruned_at is None

    prune_webhook_payloads(db, days=90, failed_days=180)
    db.refresh(row)
    assert row.payload_pruned_at is not None
