from __future__ import annotations

import base64
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import jsonschema
import pytest

from scripts.release_authority_snapshot import (
    AuthorityError,
    CURRENT_RELEASE_AUTHORITY_ROUTE,
    CURRENT_RELEASE_CONVERGENCE_ROUTES,
    SCORECARD_DIMENSIONS,
    SCORECARD_EVIDENCE_BY_CELL,
    SCORECARD_JOURNEYS_BY_SURFACE,
    SCORECARD_OWNERS_BY_SURFACE,
    SCORECARD_SURFACES,
    _validate_scorecard,
    derive_manifest_projection,
    validate_approved_scope,
)
from scripts import materialize_public_release_channel as release_channel


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
MATERIALIZE = SCRIPTS / "materialize_release_authority_snapshot.py"
VERIFY = SCRIPTS / "verify_release_authority_snapshot.py"
PUBLISH_REQUEST = SCRIPTS / "materialize_release_authority_publish_request.py"
VERIFY_PUBLISH_RESPONSE = SCRIPTS / "verify_release_authority_publish_response.py"
AUTHORITY_SCHEMA = ROOT / "contracts" / "release-authority-v2.schema.json"
COMMIT = "b" * 40
ARTIFACT_SHA = "a" * 64
SCOPE_FILE_NAME = "RELEASE_SCOPE_DECISION.approved.json"
FIXTURES = ROOT / "tests" / "fixtures"


def write_json(path: Path, value: object) -> None:
    path.write_text(
        json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def approved_scope_for_manifest(payload: dict[str, object]) -> dict[str, object]:
    platforms: dict[str, dict[str, object]] = {}
    fallback: dict[str, list[str]] = {}
    for route in payload["desktopTupleCoverage"]["desktopRouteTruth"]:
        platform = route["platform"]
        if route["routeRole"] == "primary":
            artifact = next(
                row for row in payload["artifacts"] if row["artifactId"] == route["artifactId"]
            )
            platforms[platform] = {
                "artifactAccessClass": (
                    "open_public"
                    if artifact["installAccessClass"] == "open_public"
                    else "account_required"
                ),
                "fallbackHeads": [],
                "platform": platform,
                "primaryHead": route["head"],
                "rid": route["rid"],
                "signingRequirement": (
                    "preview_unsigned_allowed"
                    if platform == "windows"
                    and next(
                        row
                        for row in payload["artifactPublicationBindings"]
                        if row["artifactId"] == route["artifactId"]
                    )["publicationState"]
                    == "preview"
                    else "signed"
                ),
            }
        else:
            fallback.setdefault(platform, []).append(route["head"])
    for platform, heads in fallback.items():
        platforms[platform]["fallbackHeads"] = sorted(heads)
    return {
        "approvedAtUtc": "2026-07-20T21:59:00Z",
        "approvedBy": "Registry release reviewer",
        "channel": "preview",
        "contractName": "chummer.release-scope-decision/v1",
        "contractVersion": 1,
        "decisionId": "registry-preview-candidate",
        "platforms": [platforms[name] for name in sorted(platforms)],
        "releaseTarget": "preview",
        "releaseVersion": payload["releaseVersion"],
        "status": "approved",
        "supportOwner": "registry-operations",
    }


def write_scope_for_manifest(manifest_path: Path) -> Path:
    scope_path = manifest_path.parent / SCOPE_FILE_NAME
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    write_json(scope_path, approved_scope_for_manifest(payload))
    return scope_path


def manifest(*, ready_posture: bool = False) -> dict[str, object]:
    version = "run-20260720-220000"
    channel = "preview"
    artifact_id = "avalonia-osx-arm64-installer"
    return {
        "contractName": "Chummer.Hub.Registry.Contracts",
        "version": version,
        "releaseVersion": version,
        "channel": channel,
        "channelId": channel,
        "status": "published",
        "rolloutState": "promoted_preview" if ready_posture else "review_required",
        "supportabilityState": "preview_supported" if ready_posture else "review_required",
        "supportOwner": "registry-operations",
        "knownIssueSummary": "Nightly candidate remains explicitly bounded.",
        "generatedAt": "2026-07-20T22:00:00Z",
        "generated_at": "2026-07-20T22:00:00Z",
        "generationId": version,
        "artifacts": [
            {
                "id": artifact_id,
                "artifactId": artifact_id,
                "head": "avalonia",
                "platform": "macos",
                "rid": "osx-arm64",
                "arch": "arm64",
                "kind": "installer",
                "downloadUrl": "/downloads/g/run-20260720-220000/files/chummer.pkg",
                "fileName": "chummer.pkg",
                "sha256": ARTIFACT_SHA,
                "sizeBytes": 4096,
                "compatibilityState": "compatible",
                "installAccessClass": "open_public",
            }
        ],
        "desktopTupleCoverage": {
            "desktopRouteTruth": [
                {
                    "artifactId": artifact_id,
                    "head": "avalonia",
                    "platform": "macos",
                    "rid": "osx-arm64",
                    "arch": "arm64",
                    "routeRole": "primary",
                    "promotionState": "promoted",
                    "updateEligibility": "eligible",
                    "installPosture": "installer_first",
                    "revokeState": "not_revoked",
                    "publicInstallRoute": "/downloads/install/" + artifact_id,
                }
            ]
        },
        "artifactPublicationBindings": [
            {
                "artifactId": artifact_id,
                "head": "avalonia",
                "platform": "macos",
                "rid": "osx-arm64",
                "arch": "arm64",
                "kind": "installer",
                "channelId": channel,
                "releaseVersion": version,
                "publicationScope": "signed-in-and-public",
                "publicationState": "published",
                "publicShelfRef": "shelf:public:preview:" + version + ":" + artifact_id,
                "publicInstallRoute": "/downloads/install/" + artifact_id,
            }
        ],
    }


def windows_review_byte_handoff_manifest() -> dict[str, object]:
    payload = manifest()
    artifact_id = "avalonia-win-x64-installer"
    payload["rolloutState"] = "public_release_review_required"
    payload["supportabilityState"] = "review_required"
    payload["artifacts"][0].update(
        {
            "id": artifact_id,
            "artifactId": artifact_id,
            "platform": "windows",
            "rid": "win-x64",
            "arch": "x64",
            "fileName": "chummer-avalonia-win-x64-installer.exe",
            "downloadUrl": (
                "/downloads/g/run-20260720-220000/files/"
                "chummer-avalonia-win-x64-installer.exe"
            ),
        }
    )
    payload["desktopTupleCoverage"]["desktopRouteTruth"][0].update(
        {
            "artifactId": artifact_id,
            "platform": "windows",
            "rid": "win-x64",
            "arch": "x64",
            "publicInstallRoute": "/downloads/install/" + artifact_id,
        }
    )
    payload["artifactPublicationBindings"][0].update(
        {
            "artifactId": artifact_id,
            "platform": "windows",
            "rid": "win-x64",
            "arch": "x64",
            "publicationState": "preview",
            "publicShelfRef": (
                "shelf:public:preview:run-20260720-220000:" + artifact_id
            ),
            "publicInstallRoute": "/downloads/install/" + artifact_id,
        }
    )
    return payload


def run_materialize(
    tmp_path: Path,
    manifest_path: Path,
    output_name: str,
    *extra: str,
    generated_at: str = "2026-07-20T22:05:00Z",
    scope_payload: dict[str, object] | None = None,
) -> subprocess.CompletedProcess[str]:
    if scope_payload is None:
        scope_path = write_scope_for_manifest(manifest_path)
    else:
        scope_path = manifest_path.parent / SCOPE_FILE_NAME
        write_json(scope_path, scope_payload)
    command = [
        sys.executable,
        str(MATERIALIZE),
        "--manifest",
        str(manifest_path),
        "--release-scope-decision",
        str(scope_path),
        "--expected-release-scope-decision-sha256",
        digest(scope_path),
        "--output-dir",
        str(tmp_path / output_name),
        "--registry-commit",
        COMMIT,
        "--decision-status",
        "review_required",
        "--generated-at",
        generated_at,
        "--next-action",
        "Verify the generation-bound public route convergence receipt.",
        "--blocking-finding",
        "Generation-bound public convergence has not closed yet.",
        *extra,
    ]
    return subprocess.run(command, text=True, capture_output=True, check=False)


def verifier_command(manifest_path: Path, envelope: Path) -> list[str]:
    scope_path = manifest_path.parent / SCOPE_FILE_NAME
    return [
        sys.executable,
        str(VERIFY),
        "--manifest",
        str(manifest_path),
        "--release-scope-decision",
        str(scope_path),
        "--expected-release-scope-decision-sha256",
        digest(scope_path),
        "--current",
        str(envelope / "CURRENT.json"),
        "--snapshot",
        str(envelope / "SNAPSHOT.json"),
        "--decision",
        str(envelope / "RELEASE_DECISION.json"),
    ]


def materialize_seed(
    tmp_path: Path,
    *,
    ready_posture: bool = False,
    generated_at: str = "2026-07-20T22:05:00Z",
) -> tuple[Path, Path]:
    manifest_path = tmp_path / "RELEASE_CHANNEL.generated.json"
    write_json(manifest_path, manifest(ready_posture=ready_posture))
    completed = run_materialize(
        tmp_path, manifest_path, "seed", generated_at=generated_at
    )
    assert completed.returncode == 0, completed.stderr
    return manifest_path, tmp_path / "seed"


def test_review_seed_materializes_exact_deterministic_envelope_and_verifies(
    tmp_path: Path,
) -> None:
    manifest_path, seed = materialize_seed(tmp_path)
    second = run_materialize(tmp_path, manifest_path, "seed-two")
    assert second.returncode == 0, second.stderr

    for name in ("CURRENT.json", "SNAPSHOT.json", "RELEASE_DECISION.json"):
        assert (seed / name).read_bytes() == (tmp_path / "seed-two" / name).read_bytes()

    current = json.loads((seed / "CURRENT.json").read_text(encoding="utf-8"))
    snapshot = json.loads((seed / "SNAPSHOT.json").read_text(encoding="utf-8"))
    decision = json.loads((seed / "RELEASE_DECISION.json").read_text(encoding="utf-8"))
    assert current == {
        "decisionSha256": digest(seed / "RELEASE_DECISION.json"),
        "releaseVersion": "run-20260720-220000",
        "snapshotSha256": digest(seed / "SNAPSHOT.json"),
        "status": "review_required",
    }
    assert snapshot["authorityContract"] == "chummer.release-authority-snapshot/v2"
    assert snapshot["manifestSha256"] == digest(manifest_path)
    assert snapshot["registryCommit"] == COMMIT
    assert snapshot["artifacts"][0]["downloadUrl"].startswith(
        "/downloads/g/run-20260720-220000/files/"
    )
    assert decision["contractName"] == "chummer.preview-release-decision/v1"
    assert "artifactHandoff" not in decision
    assert decision["verdict"] == "PREVIEW_RELEASE_REVIEW_REQUIRED"
    assert decision["authoritySnapshotSha256"] == ""
    assert decision["scorecardSha256"] == ""
    assert decision["blockingFindings"] == [
        {
            "id": "preview_1",
            "severity": "release_truth",
            "summary": "Generation-bound public convergence has not closed yet.",
        }
    ]

    verified = subprocess.run(
        verifier_command(manifest_path, seed),
        text=True,
        capture_output=True,
        check=False,
    )
    assert verified.returncode == 0, verified.stderr
    assert json.loads(verified.stdout)["status"] == "review_required"


@pytest.mark.parametrize("compatibility", ["compatible", "unknown"])
def test_scope_approved_windows_unsigned_preview_materializes_explicit_v2_byte_handoff(
    tmp_path: Path,
    compatibility: str,
) -> None:
    manifest_path = tmp_path / "RELEASE_CHANNEL.generated.json"
    payload = windows_review_byte_handoff_manifest()
    payload["artifacts"][0]["compatibilityState"] = compatibility
    payload.pop("supportOwner")
    write_json(manifest_path, payload)
    scope = approved_scope_for_manifest(payload)

    completed = run_materialize(
        tmp_path,
        manifest_path,
        "review-byte-handoff",
        scope_payload=scope,
    )
    assert completed.returncode == 0, completed.stderr

    envelope = tmp_path / "review-byte-handoff"
    snapshot = json.loads(
        (envelope / "SNAPSHOT.json").read_text(encoding="utf-8")
    )
    decision = json.loads(
        (envelope / "RELEASE_DECISION.json").read_text(encoding="utf-8")
    )
    scope_sha256 = digest(tmp_path / SCOPE_FILE_NAME)
    artifact = snapshot["artifacts"][0]

    assert artifact["compatibilityState"] == compatibility
    assert json.loads(manifest_path.read_bytes())["artifacts"][0]["compatibilityState"] == compatibility
    assert snapshot["releaseDecisionStatus"] == "review_required"
    assert snapshot["rolloutState"] == "public_release_review_required"
    assert snapshot["supportabilityState"] == "review_required"
    assert snapshot["downloadAccessPosture"] == "open_public"
    assert snapshot["artifactCount"] == 1
    assert decision["contractName"] == "chummer.preview-release-decision/v2"
    assert decision["status"] == "review_required"
    assert decision["releaseDecisionStatus"] == "review_required"
    assert decision["verdict"] == "PREVIEW_RELEASE_REVIEW_REQUIRED"
    assert decision["releaseScopeDecisionSha256"] == scope_sha256
    assert decision["artifactHandoff"] == {
        "arch": artifact["arch"],
        "artifactAccessClass": "open_public",
        "artifactId": artifact["artifactId"],
        "channel": "preview",
        "contractName": "chummer.public-preview-byte-handoff/v1",
        "downloadUrl": artifact["downloadUrl"],
        "head": artifact["head"],
        "platform": "windows",
        "publicInstallRoute": artifact["publicInstallRoute"],
        "releaseScopeDecisionSha256": scope_sha256,
        "releaseVersion": payload["releaseVersion"],
        "rid": "win-x64",
        "sha256": artifact["sha256"],
        "signingRequirement": "preview_unsigned_allowed",
        "sizeBytes": artifact["sizeBytes"],
        "sourcePublicationState": "preview",
        "status": "approved_public_preview_bytes",
    }
    jsonschema.validate(
        decision,
        json.loads(AUTHORITY_SCHEMA.read_text(encoding="utf-8")),
    )
    jsonschema.validate(snapshot, json.loads(AUTHORITY_SCHEMA.read_text(encoding="utf-8")))

    verified = subprocess.run(
        verifier_command(manifest_path, envelope),
        text=True,
        capture_output=True,
        check=False,
    )
    assert verified.returncode == 0, verified.stderr
    assert json.loads(verified.stdout)["status"] == "review_required"


def test_release_authority_rejects_missing_manifest_support_owner(
    tmp_path: Path,
) -> None:
    payload = manifest()
    payload.pop("supportOwner")
    manifest_path = tmp_path / "RELEASE_CHANNEL.generated.json"
    write_json(manifest_path, payload)

    completed = run_materialize(tmp_path, manifest_path, "missing-support-owner")

    assert completed.returncode == 1
    assert (
        "manifest supportOwner is required outside the exact scope-approved "
        "review byte handoff"
        in completed.stderr
    )
    assert not (tmp_path / "missing-support-owner").exists()


def test_release_authority_rejects_manifest_support_owner_scope_drift(
    tmp_path: Path,
) -> None:
    payload = manifest()
    payload["supportOwner"] = "different-operations-owner"
    manifest_path = tmp_path / "RELEASE_CHANNEL.generated.json"
    write_json(manifest_path, payload)

    completed = run_materialize(tmp_path, manifest_path, "support-owner-drift")

    assert completed.returncode == 1
    assert (
        "manifest supportOwner contradicts the approved release scope"
        in completed.stderr
    )
    assert not (tmp_path / "support-owner-drift").exists()


@pytest.mark.parametrize(
    "case",
    [
        "signed_scope",
        "protected_scope",
        "revoked",
        "off_scope",
        "mixed_scope",
        "optimistic_posture",
    ],
)
@pytest.mark.parametrize("compatibility", ["compatible", "unknown"])
def test_review_byte_handoff_rejects_any_nonexact_scope_or_release_posture(
    tmp_path: Path,
    case: str,
    compatibility: str,
) -> None:
    payload = windows_review_byte_handoff_manifest()
    payload["artifacts"][0]["compatibilityState"] = compatibility
    if case == "revoked":
        payload["desktopTupleCoverage"]["desktopRouteTruth"][0][
            "revokeState"
        ] = "revoked"
    elif case == "mixed_scope":
        linux_artifact = copy.deepcopy(payload["artifacts"][0])
        linux_artifact.update(
            {
                "id": "avalonia-linux-x64-installer",
                "artifactId": "avalonia-linux-x64-installer",
                "platform": "linux",
                "rid": "linux-x64",
                "downloadUrl": (
                    "/downloads/g/run-20260720-220000/files/"
                    "chummer-avalonia-linux-x64-installer.deb"
                ),
            }
        )
        payload["artifacts"].append(linux_artifact)
        linux_route = copy.deepcopy(
            payload["desktopTupleCoverage"]["desktopRouteTruth"][0]
        )
        linux_route.update(
            {
                "artifactId": "avalonia-linux-x64-installer",
                "platform": "linux",
                "rid": "linux-x64",
                "publicInstallRoute": (
                    "/downloads/install/avalonia-linux-x64-installer"
                ),
            }
        )
        payload["desktopTupleCoverage"]["desktopRouteTruth"].append(linux_route)
        linux_binding = copy.deepcopy(payload["artifactPublicationBindings"][0])
        linux_binding.update(
            {
                "artifactId": "avalonia-linux-x64-installer",
                "platform": "linux",
                "rid": "linux-x64",
                "publicationState": "published",
                "publicShelfRef": (
                    "shelf:public:preview:run-20260720-220000:"
                    "avalonia-linux-x64-installer"
                ),
                "publicInstallRoute": (
                    "/downloads/install/avalonia-linux-x64-installer"
                ),
            }
        )
        payload["artifactPublicationBindings"].append(linux_binding)
    elif case == "optimistic_posture":
        payload["rolloutState"] = "promoted_preview"
        payload["supportabilityState"] = "preview_supported"

    scope = approved_scope_for_manifest(payload)
    if case == "signed_scope":
        scope["platforms"][0]["signingRequirement"] = "signed"
    elif case == "protected_scope":
        scope["platforms"][0]["artifactAccessClass"] = "account_required"
    elif case == "off_scope":
        scope["platforms"][0].update(
            {
                "platform": "macos",
                "rid": "osx-arm64",
                "signingRequirement": "signed",
            }
        )

    manifest_path = tmp_path / "RELEASE_CHANNEL.generated.json"
    write_json(manifest_path, payload)
    completed = run_materialize(
        tmp_path,
        manifest_path,
        "rejected",
        scope_payload=scope,
    )

    assert completed.returncode == 1
    assert not (tmp_path / "rejected").exists()


@pytest.mark.parametrize(
    "case",
    [
        "incompatible", "missing_compatibility", "ordinary", "published_binding",
        "wrong_platform", "wrong_head", "wrong_rid", "wrong_arch",
        "wrong_artifact_id", "wrong_access", "wrong_kind", "wrong_route",
        "invalid_scope", "wrong_scope_digest", "missing_scope", "wrong_profile",
    ],
)
def test_unknown_review_handoff_rejects_missing_or_contradictory_bindings(
    tmp_path: Path, case: str,
) -> None:
    payload = windows_review_byte_handoff_manifest()
    payload["artifacts"][0]["compatibilityState"] = "unknown"
    scope = approved_scope_for_manifest(payload)
    artifact = payload["artifacts"][0]
    if case == "incompatible":
        artifact["compatibilityState"] = "incompatible"
    elif case == "missing_compatibility":
        artifact.pop("compatibilityState")
    elif case == "ordinary":
        payload["rolloutState"] = "review_required"
    elif case == "published_binding":
        payload["artifactPublicationBindings"][0]["publicationState"] = "published"
    elif case.startswith("wrong_") and case not in {"wrong_scope_digest", "wrong_route", "wrong_profile"}:
        field, value = {
            "wrong_platform": ("platform", "linux"),
            "wrong_head": ("head", "blazor-desktop"),
            "wrong_rid": ("rid", "win-arm64"),
            "wrong_arch": ("arch", "arm64"),
            "wrong_artifact_id": ("artifactId", "other-installer"),
            "wrong_access": ("installAccessClass", "account_required"),
            "wrong_kind": ("kind", "archive"),
        }[case]
        artifact[field] = value
        # Keep the publication and route tuple consistent so these cases test
        # the narrow unknown gate, rather than an incidental tuple mismatch.
        route = payload["desktopTupleCoverage"]["desktopRouteTruth"][0]
        binding = payload["artifactPublicationBindings"][0]
        if field in {"head", "platform", "rid", "arch", "artifactId", "kind"}:
            binding[field] = value
            if field != "kind":
                route[field] = value
        if field == "head":
            scope["platforms"][0]["primaryHead"] = value
        elif field == "rid":
            scope["platforms"][0]["rid"] = value
        elif field == "platform":
            artifact["rid"] = route["rid"] = binding["rid"] = "linux-x64"
            scope["platforms"][0].update(platform="linux", rid="linux-x64", signingRequirement="signed")
        elif field == "artifactId":
            artifact["id"] = value
            route["publicInstallRoute"] = binding["publicInstallRoute"] = "/downloads/install/" + value
        elif field == "installAccessClass":
            scope["platforms"][0]["artifactAccessClass"] = value
            artifact["downloadUrl"] = route["publicInstallRoute"] = binding["publicInstallRoute"] = (
                "/downloads/g/run-20260720-220000/install/" + artifact["artifactId"]
            )
    elif case == "wrong_route":
        payload["artifactPublicationBindings"][0]["publicInstallRoute"] = "/downloads/install/other-installer"
    elif case == "invalid_scope":
        scope["status"] = "review_required"
    elif case == "wrong_profile":
        scope["releaseTarget"] = "stable"
    manifest_path = tmp_path / "RELEASE_CHANNEL.generated.json"
    write_json(manifest_path, payload)
    extra = ("--expected-release-scope-decision-sha256", "f" * 64) if case == "wrong_scope_digest" else ()
    if case == "missing_scope":
        extra = ("--release-scope-decision", str(tmp_path / "absent-scope.json"))
    completed = run_materialize(tmp_path, manifest_path, "rejected", *extra, scope_payload=scope)
    assert completed.returncode == 1
    assert not (tmp_path / "rejected").exists()


@pytest.mark.parametrize("decision_status", [None, "review_required", "preview_ready", "stable_ready"])
@pytest.mark.parametrize("with_scope", [False, True])
def test_unknown_compatibility_never_enters_ordinary_or_ready_projection(
    tmp_path: Path, decision_status: str | None, with_scope: bool,
) -> None:
    payload = windows_review_byte_handoff_manifest()
    payload["artifacts"][0]["compatibilityState"] = "unknown"
    # Published bindings cannot use the exception even with otherwise exact scope.
    payload["artifactPublicationBindings"][0]["publicationState"] = "published"
    scope_path = tmp_path / SCOPE_FILE_NAME
    scope = approved_scope_for_manifest(payload)
    scope["platforms"][0]["signingRequirement"] = "preview_unsigned_allowed"
    write_json(scope_path, scope)
    approved = validate_approved_scope(scope_path.read_bytes(), scope, digest(scope_path))
    with pytest.raises(AuthorityError, match="is not compatible"):
        derive_manifest_projection(
            payload, ARTIFACT_SHA,
            approved_scope=approved if with_scope else None,
            decision_status=decision_status,
        )


@pytest.mark.parametrize("case", [
    "v1", "handoff_sha256", "handoff_route", "handoff_signing", "scope_digest",
    "missing_handoff", "snapshot_compatible", "snapshot_incompatible",
])
def test_unknown_review_envelope_requires_exact_v2_handoff_after_digest_rebinding(
    tmp_path: Path, case: str,
) -> None:
    payload = windows_review_byte_handoff_manifest()
    payload["artifacts"][0]["compatibilityState"] = "unknown"
    manifest_path = tmp_path / "RELEASE_CHANNEL.generated.json"
    write_json(manifest_path, payload)
    completed = run_materialize(tmp_path, manifest_path, "seed")
    assert completed.returncode == 0, completed.stderr
    seed = tmp_path / "seed"
    decision_path = seed / "RELEASE_DECISION.json"
    snapshot_path = seed / "SNAPSHOT.json"
    current_path = seed / "CURRENT.json"
    decision = json.loads(decision_path.read_bytes())
    snapshot = json.loads(snapshot_path.read_bytes())
    current = json.loads(current_path.read_bytes())
    if case == "v1":
        decision["contractName"] = "chummer.preview-release-decision/v1"
        decision.pop("artifactHandoff")
    elif case == "missing_handoff":
        decision.pop("artifactHandoff")
    elif case == "scope_digest":
        decision["releaseScopeDecisionSha256"] = "f" * 64
        decision["artifactHandoff"]["releaseScopeDecisionSha256"] = "f" * 64
    elif case.startswith("snapshot_"):
        snapshot["artifacts"][0]["compatibilityState"] = case.removeprefix("snapshot_")
    else:
        field, value = {
            "handoff_sha256": ("sha256", "f" * 64),
            "handoff_route": ("publicInstallRoute", "/downloads/install/other-installer"),
            "handoff_signing": ("signingRequirement", "signed"),
        }[case]
        decision["artifactHandoff"][field] = value
    write_json(decision_path, decision)
    snapshot["releaseDecisionSha256"] = digest(decision_path)
    write_json(snapshot_path, snapshot)
    current.update(decisionSha256=digest(decision_path), snapshotSha256=digest(snapshot_path))
    write_json(current_path, current)
    verified = subprocess.run(verifier_command(manifest_path, seed), text=True, capture_output=True)
    assert verified.returncode == 1


def test_preview_ready_never_reinterprets_preview_publication_as_ready(
    tmp_path: Path,
) -> None:
    payload = windows_review_byte_handoff_manifest()
    manifest_path = tmp_path / "RELEASE_CHANNEL.generated.json"
    scope_path = tmp_path / SCOPE_FILE_NAME
    write_json(manifest_path, payload)
    write_json(scope_path, approved_scope_for_manifest(payload))
    approved_scope = validate_approved_scope(
        scope_path.read_bytes(),
        json.loads(scope_path.read_text(encoding="utf-8")),
        digest(scope_path),
    )

    with pytest.raises(AuthorityError, match="publication binding is not published"):
        derive_manifest_projection(
            payload,
            digest(manifest_path),
            approved_scope=approved_scope,
            decision_status="preview_ready",
        )


def test_unsigned_preview_compatibility_preserves_absent_packaging_fields() -> None:
    canonical = {
        "registry_commit": COMMIT,
        "publicationProfile": "windows_unsigned_preview_v1",
        "artifacts": [{"artifactId": "windows-installer", "fileName": "setup.exe"}],
    }

    projected = release_channel.compatibility_payload(canonical)["downloads"][0]

    for field in (
        "installerMode",
        "payloadAcquisitionMode",
        "payloadFileName",
        "payloadDownloadUrl",
        "payloadSha256",
        "payloadSizeBytes",
    ):
        assert field not in projected
    assert projected["fileName"] == "setup.exe"
    assert projected["sha256"] is None  # Unrelated null projection stays unchanged.


@pytest.mark.parametrize(
    "field",
    (
        "installerMode",
        "payloadAcquisitionMode",
        "payloadFileName",
        "payloadDownloadUrl",
        "payloadSha256",
        "payloadSizeBytes",
    ),
)
@pytest.mark.parametrize("value", (None, "", False, "partial"))
def test_unsigned_preview_compatibility_preserves_explicit_packaging_claims(
    field: str, value: object,
) -> None:
    canonical = {
        "registry_commit": COMMIT,
        "publicationProfile": "windows_unsigned_preview_v1",
        "artifacts": [{"fileName": "setup.exe", field: value}],
    }

    projected = release_channel.compatibility_payload(canonical)["downloads"][0]

    assert field in projected
    assert projected[field] == value
    assert type(projected[field]) is type(value)


@pytest.mark.parametrize("profile", (None, "full_release", "windows_unsigned_preview_v1 "))
def test_other_profiles_keep_compatibility_packaging_projection(profile: str | None) -> None:
    canonical = {"registry_commit": COMMIT, "artifacts": [{"fileName": "setup.exe"}]}
    if profile is not None:
        canonical["publicationProfile"] = profile

    projected = release_channel.compatibility_payload(canonical)["downloads"][0]

    for field in (
        "installerMode",
        "payloadFileName",
        "payloadDownloadUrl",
        "payloadSha256",
        "payloadSizeBytes",
    ):
        assert field in projected
        assert projected[field] is None
    assert "payloadAcquisitionMode" not in projected


@pytest.mark.parametrize("profile", ("", "full_release", "windows_unsigned_preview_v1"))
def test_compatibility_preserves_bootstrap_packaging(profile: str) -> None:
    packaging = {
        "installerMode": "bootstrap",
        "payloadAcquisitionMode": "download",
        "payloadFileName": "payload.zip",
        "payloadDownloadUrl": "https://example.test/payload.zip",
        "payloadSha256": ARTIFACT_SHA,
        "payloadSizeBytes": 123,
    }
    canonical = {
        "registry_commit": COMMIT,
        "publicationProfile": profile,
        "artifacts": [{"fileName": "setup.exe", **packaging}],
    }

    projected = release_channel.compatibility_payload(canonical)["downloads"][0]

    assert {field: projected[field] for field in packaging} == packaging
    assert [field for field in projected if field in packaging] == list(packaging)


def test_long_flagship_readiness_summary_round_trips_through_release_authority(
    tmp_path: Path,
) -> None:
    readiness = {
        "desktopClientReady": False,
        "reason": "Launch-critical detailed evidence remains review-required. " * 64,
        "launchBlockers": [
            f"launch blocker {index}: detailed nested evidence remains available"
            for index in range(1, 129)
        ],
        "coverageGapKeys": [f"coverage.gap.{index}" for index in range(1, 129)],
    }
    known_issue_summary = release_channel.derive_known_issue_summary(
        "preview",
        "published",
        {},
        desktop_coverage_complete=True,
        coverage={},
        flagship_readiness=readiness,
    )
    supportability_summary = release_channel.derive_supportability_summary(
        "preview",
        "published",
        {},
        desktop_coverage_complete=True,
        coverage={},
        flagship_readiness=readiness,
    )
    assert len(known_issue_summary) <= release_channel.PUBLIC_RELEASE_SUMMARY_MAX_LENGTH
    assert len(supportability_summary) <= release_channel.PUBLIC_RELEASE_SUMMARY_MAX_LENGTH
    assert "128 launch blockers and 128 coverage gaps remain" in known_issue_summary
    assert "review-required" in supportability_summary

    payload = manifest()
    payload["knownIssueSummary"] = known_issue_summary
    payload["supportabilitySummary"] = supportability_summary
    payload["releaseProof"] = {"flagshipReadiness": readiness}
    manifest_path = tmp_path / "RELEASE_CHANNEL.generated.json"
    write_json(manifest_path, payload)

    completed = run_materialize(tmp_path, manifest_path, "long-readiness")
    assert completed.returncode == 0, completed.stderr
    envelope = tmp_path / "long-readiness"
    verified = subprocess.run(
        verifier_command(manifest_path, envelope),
        text=True,
        capture_output=True,
        check=False,
    )
    assert verified.returncode == 0, verified.stderr
    snapshot = json.loads((envelope / "SNAPSHOT.json").read_text(encoding="utf-8"))
    assert snapshot["knownIssueSummary"] == known_issue_summary
    assert payload["releaseProof"]["flagshipReadiness"]["launchBlockers"] == readiness[
        "launchBlockers"
    ]


def test_review_seed_materializes_exact_registry_publish_request(tmp_path: Path) -> None:
    manifest_path, seed = materialize_seed(tmp_path)
    scope_path = manifest_path.parent / SCOPE_FILE_NAME
    output = tmp_path / "publish-request.json"
    completed = subprocess.run(
        [
            sys.executable,
            str(PUBLISH_REQUEST),
            "--manifest",
            str(manifest_path),
            "--release-scope-decision",
            str(scope_path),
            "--expected-release-scope-decision-sha256",
            digest(scope_path),
            "--current",
            str(seed / "CURRENT.json"),
            "--snapshot",
            str(seed / "SNAPSHOT.json"),
            "--decision",
            str(seed / "RELEASE_DECISION.json"),
            "--expected-current-snapshot-sha256",
            "none",
            "--output",
            str(output),
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    receipt = json.loads(completed.stdout)
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert receipt["status"] == "review_required"
    assert payload["expectedCurrentSnapshotSha256"] is None
    assert payload["metadata"]["releaseVersion"] == "run-20260720-220000"
    assert payload["metadata"]["registryCommit"] == COMMIT
    assert payload["metadata"]["artifacts"][0]["artifactId"] == (
        "avalonia-osx-arm64-installer"
    )
    assert base64.b64decode(payload["manifestBytes"], validate=True) == (
        manifest_path.read_bytes()
    )
    assert payload["expectedReleaseScopeDecisionSha256"] == digest(scope_path)
    assert base64.b64decode(payload["releaseScopeDecisionBytes"], validate=True) == (
        scope_path.read_bytes()
    )
    assert base64.b64decode(payload["releaseDecisionBytes"], validate=True) == (
        seed / "RELEASE_DECISION.json"
    ).read_bytes()

    repeated = subprocess.run(
        completed.args,
        text=True,
        capture_output=True,
        check=False,
    )
    assert repeated.returncode == 1
    assert "output already exists" in repeated.stderr


def test_registry_publish_response_verifier_binds_exact_response_bytes(
    tmp_path: Path,
) -> None:
    manifest_path, seed = materialize_seed(tmp_path)
    scope_path = manifest_path.parent / SCOPE_FILE_NAME
    current = json.loads((seed / "CURRENT.json").read_text(encoding="utf-8"))
    snapshot = json.loads((seed / "SNAPSHOT.json").read_text(encoding="utf-8"))
    response_path = tmp_path / "response.json"
    response = {
        "current": current,
        "snapshot": snapshot,
        "snapshotBytes": base64.b64encode((seed / "SNAPSHOT.json").read_bytes()).decode(
            "ascii"
        ),
        "manifestBytes": base64.b64encode(manifest_path.read_bytes()).decode("ascii"),
        "releaseDecisionBytes": base64.b64encode(
            (seed / "RELEASE_DECISION.json").read_bytes()
        ).decode("ascii"),
    }
    write_json(response_path, response)
    receipt = tmp_path / "publish-response.receipt.json"
    command = [
        sys.executable,
        str(VERIFY_PUBLISH_RESPONSE),
        "--manifest",
        str(manifest_path),
        "--release-scope-decision",
        str(scope_path),
        "--expected-release-scope-decision-sha256",
        digest(scope_path),
        "--current",
        str(seed / "CURRENT.json"),
        "--snapshot",
        str(seed / "SNAPSHOT.json"),
        "--decision",
        str(seed / "RELEASE_DECISION.json"),
        "--response",
        str(response_path),
        "--output",
        str(receipt),
    ]
    completed = subprocess.run(command, text=True, capture_output=True, check=False)
    assert completed.returncode == 0, completed.stderr
    assert json.loads(receipt.read_text(encoding="utf-8")) == {
        "contractName": "chummer.registry-release-authority-publish-response/v1",
        "decisionSha256": digest(seed / "RELEASE_DECISION.json"),
        "manifestSha256": digest(manifest_path),
        "releaseDecisionStatus": "review_required",
        "releaseVersion": "run-20260720-220000",
        "snapshotSha256": digest(seed / "SNAPSHOT.json"),
        "status": "pass",
    }

    response["releaseDecisionBytes"] = base64.b64encode(b"{}\n").decode("ascii")
    write_json(tmp_path / "tampered-response.json", response)
    tampered = command.copy()
    tampered[tampered.index(str(response_path))] = str(
        tmp_path / "tampered-response.json"
    )
    tampered[tampered.index(str(receipt))] = str(tmp_path / "tampered.receipt.json")
    rejected = subprocess.run(tampered, text=True, capture_output=True, check=False)
    assert rejected.returncode == 1
    assert "differs from exact expected bytes" in rejected.stderr
    assert not (tmp_path / "tampered.receipt.json").exists()


def test_review_seed_rejects_missing_blocker_and_existing_output(tmp_path: Path) -> None:
    manifest_path = tmp_path / "manifest.json"
    write_json(manifest_path, manifest())
    scope_path = write_scope_for_manifest(manifest_path)
    no_blocker = subprocess.run(
        [
            sys.executable,
            str(MATERIALIZE),
            "--manifest",
            str(manifest_path),
            "--release-scope-decision",
            str(scope_path),
            "--expected-release-scope-decision-sha256",
            digest(scope_path),
            "--output-dir",
            str(tmp_path / "missing-blocker"),
            "--registry-commit",
            COMMIT,
            "--decision-status",
            "review_required",
            "--generated-at",
            "2026-07-20T22:05:00Z",
            "--next-action",
            "Close convergence.",
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert no_blocker.returncode == 1
    assert "requires at least one blocking finding" in no_blocker.stderr

    first = run_materialize(tmp_path, manifest_path, "immutable")
    second = run_materialize(tmp_path, manifest_path, "immutable")
    assert first.returncode == 0
    assert second.returncode == 1
    assert "already exists" in second.stderr


def test_same_version_wrong_approved_scope_is_rejected(tmp_path: Path) -> None:
    manifest_path = tmp_path / "manifest.json"
    write_json(manifest_path, manifest())
    baseline = run_materialize(tmp_path, manifest_path, "baseline")
    assert baseline.returncode == 0, baseline.stderr
    scope_path = manifest_path.parent / SCOPE_FILE_NAME
    old_digest = digest(scope_path)
    wrong_scope = json.loads(scope_path.read_text(encoding="utf-8"))
    assert wrong_scope["releaseVersion"] == "run-20260720-220000"
    wrong_scope["platforms"][0]["primaryHead"] = "blazor-desktop"
    write_json(scope_path, wrong_scope)
    command = list(baseline.args)
    command[command.index(old_digest)] = digest(scope_path)
    command[command.index(str(tmp_path / "baseline"))] = str(tmp_path / "wrong-scope")

    rejected = subprocess.run(command, text=True, capture_output=True, check=False)

    assert rejected.returncode == 1
    assert "does not match the exact manifest candidate scope" in rejected.stderr
    assert not (tmp_path / "wrong-scope").exists()


@pytest.mark.parametrize("shadow_name", ["supportOwner", "SupportOwner"])
def test_approved_scope_rejects_duplicate_or_case_shadowed_json(
    tmp_path: Path,
    shadow_name: str,
) -> None:
    manifest_path = tmp_path / "manifest.json"
    write_json(manifest_path, manifest())
    baseline = run_materialize(tmp_path, manifest_path, "baseline")
    assert baseline.returncode == 0, baseline.stderr
    scope_path = manifest_path.parent / SCOPE_FILE_NAME
    old_digest = digest(scope_path)
    raw = scope_path.read_text(encoding="utf-8").rstrip("\n")
    raw = raw[:-1] + ',"%s":"shadow-owner"}\n' % shadow_name
    scope_path.write_text(raw, encoding="utf-8")
    command = list(baseline.args)
    command[command.index(old_digest)] = digest(scope_path)
    command[command.index(str(tmp_path / "baseline"))] = str(
        tmp_path / ("shadow-" + shadow_name)
    )

    rejected = subprocess.run(command, text=True, capture_output=True, check=False)

    assert rejected.returncode == 1
    assert "duplicate or case-shadowed property" in rejected.stderr


@pytest.mark.parametrize(
    "bad_url",
    [
        "/downloads/files/chummer.pkg",
        "https://chummer.run/downloads/g/generation/files/chummer.pkg",
        "http://chummer.run/downloads/g/generation/files/chummer.pkg",
        "https://user:secret@chummer.run/downloads/g/generation/files/chummer.pkg",
        "https://chummer.run/downloads/g/../files/chummer.pkg",
        "https://chummer.run/downloads/g/generation/files/chummer.pkg?latest=1",
    ],
)
def test_materializer_rejects_mutable_or_unsafe_artifact_urls(
    tmp_path: Path, bad_url: str
) -> None:
    payload = manifest()
    payload["artifacts"][0]["downloadUrl"] = bad_url
    manifest_path = tmp_path / "manifest.json"
    write_json(manifest_path, payload)
    completed = run_materialize(tmp_path, manifest_path, "out")
    assert completed.returncode == 1
    assert not (tmp_path / "out").exists()


def test_materializer_rejects_artifact_url_generation_drift(tmp_path: Path) -> None:
    payload = manifest()
    payload["artifacts"][0]["downloadUrl"] = (
        "/downloads/g/a-different-generation/files/chummer.pkg"
    )
    manifest_path = tmp_path / "manifest.json"
    write_json(manifest_path, payload)

    completed = run_materialize(tmp_path, manifest_path, "out")

    assert completed.returncode == 1
    assert "generation must equal manifest generationId" in completed.stderr
    assert not (tmp_path / "out").exists()


def test_materializer_rejects_artifact_url_file_name_drift(tmp_path: Path) -> None:
    payload = manifest()
    payload["artifacts"][0]["downloadUrl"] = (
        "/downloads/g/run-20260720-220000/files/a-different-installer.pkg"
    )
    manifest_path = tmp_path / "manifest.json"
    write_json(manifest_path, payload)

    completed = run_materialize(tmp_path, manifest_path, "out")

    assert completed.returncode == 1
    assert "downloadUrl file must equal artifact fileName" in completed.stderr
    assert not (tmp_path / "out").exists()


def test_verifier_rejects_manifest_and_decision_byte_tampering(tmp_path: Path) -> None:
    manifest_path, seed = materialize_seed(tmp_path)
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    payload["knownIssueSummary"] = "Tampered after authority materialization."
    write_json(manifest_path, payload)
    completed = subprocess.run(
        verifier_command(manifest_path, seed),
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 1
    assert "manifestSha256" in completed.stderr or "manifest" in completed.stderr


def test_protected_artifact_binds_generation_install_route_exactly(tmp_path: Path) -> None:
    payload = manifest()
    artifact_id = payload["artifacts"][0]["artifactId"]
    protected_route = "/downloads/g/run-20260720-220000/install/" + artifact_id
    payload["artifacts"][0]["installAccessClass"] = "account_required"
    payload["artifacts"][0]["downloadUrl"] = protected_route
    payload["desktopTupleCoverage"]["desktopRouteTruth"][0]["publicInstallRoute"] = protected_route
    payload["artifactPublicationBindings"][0]["publicInstallRoute"] = protected_route
    manifest_path = tmp_path / "manifest.json"
    write_json(manifest_path, payload)

    completed = run_materialize(tmp_path, manifest_path, "protected")
    assert completed.returncode == 0, completed.stderr
    snapshot = json.loads(
        (tmp_path / "protected" / "SNAPSHOT.json").read_text(encoding="utf-8")
    )
    row = snapshot["artifacts"][0]
    assert row["downloadUrl"] == protected_route
    assert row["publicInstallRoute"] == protected_route
    assert snapshot["downloadAccessPosture"] == "account_required"


def test_protected_artifact_rejects_distinct_public_route(tmp_path: Path) -> None:
    payload = manifest()
    artifact_id = payload["artifacts"][0]["artifactId"]
    payload["artifacts"][0]["installAccessClass"] = "account_required"
    payload["artifacts"][0]["downloadUrl"] = (
        "/downloads/g/run-20260720-220000/install/" + artifact_id
    )
    manifest_path = tmp_path / "manifest.json"
    write_json(manifest_path, payload)

    completed = run_materialize(tmp_path, manifest_path, "protected")
    assert completed.returncode == 1
    assert "must equal" in completed.stderr


def passing_scorecard(
    *,
    stable: bool = False,
    duplicate_evidence_values: bool = False,
    release_version: str = "run-20260720-220000",
    release_scope_decision_sha256: str = "1" * 64,
    manifest_sha256: str = "2" * 64,
    authority_snapshot_sha256: str = "3" * 64,
    release_decision_sha256: str = "4" * 64,
) -> dict[str, object]:
    surfaces = list(SCORECARD_SURFACES)
    dimensions = list(SCORECARD_DIMENSIONS)
    score = 3 if stable else 2
    shared_action = "Close the shared bounded preview action."
    shared_gap = "Shared evidence has not reached the stable bar"
    journey_source_sha256 = hashlib.sha256(b"canonical journey aggregate").hexdigest()
    row_catalog: dict[str, dict[str, object]] = {}

    def evidence_row(item_id: str, *, journey: bool) -> dict[str, object]:
        if item_id in row_catalog:
            return copy.deepcopy(row_catalog[item_id])
        source_sha256 = (
            journey_source_sha256
            if journey
            else hashlib.sha256(item_id.encode("utf-8")).hexdigest()
        )
        owner = "owner_%s" % item_id
        item_actions = (
            [shared_action, shared_action]
            if duplicate_evidence_values
            else ["Close the bounded preview action for %s." % item_id]
        )
        row: dict[str, object] = {
            "id": item_id,
            "path": "evidence/journeys.json" if journey else "evidence/%s.json" % item_id,
            "source_status": "pass",
            "generated_at": "2026-07-20T22:04:00Z",
            "score": score,
            "status": "pass" if stable else "preview",
            "bounded_owner": "" if stable else owner,
            "next_actions": [] if stable else item_actions,
            "failure": "" if stable else (
                shared_gap
                if duplicate_evidence_values
                else "%s has not reached the stable bar" % item_id
            ),
            "preview_failure": "",
            "source_sha256": source_sha256,
            "preview_evidence": None,
        }
        if not journey:
            row["source_verdict"] = "SOURCE_PASS"
        if stable:
            row["source_release_version"] = release_version
            row["candidate_evidence"] = {
                "contract_name": "chummer.campaign-operability-candidate-evidence/v1",
                "contract_version": 1,
                "release_version": release_version,
                "release_scope_decision_sha256": release_scope_decision_sha256,
                "manifest_sha256": manifest_sha256,
                "authority_snapshot_sha256": authority_snapshot_sha256,
                "release_decision_sha256": release_decision_sha256,
                "registry_commit": COMMIT,
                "source_receipt_sha256": source_sha256,
            }
        else:
            proof = {
                "contract_name": "chummer.campaign_operability_preview_evidence",
                "contract_version": 2,
                "status": "pass",
                "release_version": release_version,
                "release_scope_decision_sha256": release_scope_decision_sha256,
                "bounded_owner": owner,
                "next_actions": item_actions,
            }
            row["preview_evidence"] = {
                "provenance_kind": "nested_declaration",
                "source_receipt_sha256": source_sha256,
                "proof_sha256": hashlib.sha256(
                    json.dumps(proof, sort_keys=True, separators=(",", ":")).encode(
                        "utf-8"
                    )
                ).hexdigest(),
                "proof": proof,
            }
        row_catalog[item_id] = copy.deepcopy(row)
        return row

    cells: list[dict[str, object]] = []
    for surface in surfaces:
        for dimension in dimensions:
            journey_ids = list(SCORECARD_JOURNEYS_BY_SURFACE[surface])
            evidence_ids = list(SCORECARD_EVIDENCE_BY_CELL[(surface, dimension)])
            rows = [evidence_row(item_id, journey=True) for item_id in journey_ids]
            rows += [evidence_row(item_id, journey=False) for item_id in evidence_ids]
            actions = [] if stable else list(
                dict.fromkeys(
                    action for row in rows for action in row["next_actions"]
                )
            )
            gaps = [] if stable else [row["failure"] for row in rows]
            cells.append(
                {
                    "surface_id": surface,
                    "dimension_id": dimension,
                    "score": score,
                    "preview_status": "pass",
                    "stable_status": "pass" if stable else "fail",
                    "owners": list(SCORECARD_OWNERS_BY_SURFACE[surface]),
                    "preview_owners": [] if stable else sorted(
                        {row["bounded_owner"] for row in rows}
                    ),
                    "next_actions": actions,
                    "journey_ids": journey_ids,
                    "evidence_ids": evidence_ids,
                    "evidence": rows,
                    "preview_blockers": [],
                    "flagship_gaps": [] if stable else gaps,
                    "failures": [] if stable else gaps,
                }
            )
    score_2_count = 0 if stable else 36
    score_3_count = 36 if stable else 0
    flagship_gaps = [
        "%s.%s: %s"
        % (cell["surface_id"], cell["dimension_id"], ", ".join(cell["failures"]))
        for cell in cells
        if cell["failures"]
    ]
    stable_status = "pass" if stable else "fail"
    stable_verdict = (
        "CAMPAIGN_OPERABILITY_READY"
        if stable
        else "CAMPAIGN_OPERABILITY_NOT_READY"
    )
    return {
        "contract_name": "chummer.campaign_operability_scorecard",
        "contract_version": 2,
        "release_version": release_version,
        "release_scope_decision_sha256": release_scope_decision_sha256,
        "releaseVersion": release_version,
        "releaseScopeDecisionSha256": release_scope_decision_sha256,
        "snapshotSha256": authority_snapshot_sha256,
        "manifestSha256": manifest_sha256,
        "releaseDecisionSha256": release_decision_sha256,
        "generated_at_utc": "2026-07-20T22:06:00Z",
        "status": stable_status,
        "verdict": stable_verdict,
        "preview_status": "pass",
        "preview_verdict": "CAMPAIGN_OPERABILITY_PREVIEW_READY",
        "stable_status": stable_status,
        "stable_verdict": stable_verdict,
        "rubric_path": "products/chummer/CAMPAIGN_OPERABILITY_SCORING_RUBRIC.yaml",
        "journey_gate_path": "$FLEET_WORKSPACE/journeys.json",
        "required_surfaces": surfaces,
        "required_dimensions": dimensions,
        "cells": cells,
        "summary": {
            "surface_count": 6,
            "dimension_count": 6,
            "cell_count": 36,
            "score_0_count": 0,
            "score_1_count": 0,
            "score_2_count": score_2_count,
            "score_3_count": score_3_count,
            "at_least_2_count": 36,
            "below_2_count": 0,
            "below_3_count": score_2_count,
            "minimum_score": score,
        },
        "preview_failures": [],
        "flagship_gaps": flagship_gaps,
        "failures": flagship_gaps,
    }


def validate_scorecard(scorecard: dict[str, object]) -> None:
    _validate_scorecard(
        scorecard,
        release_version=scorecard["release_version"],
        release_scope_decision_sha256=scorecard["release_scope_decision_sha256"],
        manifest_sha256=scorecard["manifestSha256"],
        authority_snapshot_sha256=scorecard["snapshotSha256"],
        release_decision_sha256=scorecard["releaseDecisionSha256"],
        registry_commit=COMMIT,
        approved_scope={
            "sha256": scorecard["release_scope_decision_sha256"],
            "releaseVersion": scorecard["release_version"],
            "supportOwner": "registry-operations",
            "platforms": ["macos"],
        },
        predecessor_snapshot={
            "supportOwner": "registry-operations",
            "nextActions": ["Monitor bounded preview support."],
        },
    )


def passing_scorecard_for_authority(
    manifest_path: Path,
    seed: Path,
    *,
    stable: bool = False,
) -> dict[str, object]:
    scope_path = manifest_path.parent / SCOPE_FILE_NAME
    scope = json.loads(scope_path.read_text(encoding="utf-8"))
    return passing_scorecard(
        stable=stable,
        release_version=scope["releaseVersion"],
        release_scope_decision_sha256=digest(scope_path),
        manifest_sha256=digest(manifest_path),
        authority_snapshot_sha256=digest(seed / "SNAPSHOT.json"),
        release_decision_sha256=digest(seed / "RELEASE_DECISION.json"),
    )


def test_scorecard_v2_accepts_evidence_backed_preview_and_stable_postures() -> None:
    validate_scorecard(passing_scorecard())
    validate_scorecard(passing_scorecard(stable=True))


def test_shared_candidate_and_cell_inventory_fixtures_are_byte_exact() -> None:
    candidate_path = FIXTURES / "campaign_operability_candidate_evidence.json"
    inventory_path = FIXTURES / "campaign_operability_cell_inventory.json"
    assert digest(candidate_path) == (
        "223fbacac6521dc56ea1a750a835bd865a3dbed6b9181ba5688ed889bf666334"
    )
    assert digest(inventory_path) == (
        "f9efeea2b70f120f9a9ad132c1f16b365acc8257e29c71d676606f7ed617d882"
    )
    candidate = json.loads(candidate_path.read_text(encoding="utf-8"))
    assert set(candidate["scorecard_row"]["candidate_evidence"]) == {
        "contract_name",
        "contract_version",
        "release_version",
        "release_scope_decision_sha256",
        "manifest_sha256",
        "authority_snapshot_sha256",
        "release_decision_sha256",
        "registry_commit",
        "source_receipt_sha256",
    }
    inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    assert inventory["contract_name"] == "chummer.campaign-operability-cell-inventory/v1"
    assert inventory["contract_version"] == 1
    assert inventory["surface_order"] == list(SCORECARD_SURFACES)
    assert inventory["dimension_order"] == list(SCORECARD_DIMENSIONS)
    assert len(inventory["cells"]) == 36
    for index, cell in enumerate(inventory["cells"]):
        surface = SCORECARD_SURFACES[index // 6]
        dimension = SCORECARD_DIMENSIONS[index % 6]
        assert cell == {
            "surface_id": surface,
            "dimension_id": dimension,
            "owners": list(SCORECARD_OWNERS_BY_SURFACE[surface]),
            "journey_ids": list(SCORECARD_JOURNEYS_BY_SURFACE[surface]),
            "evidence_ids": list(SCORECARD_EVIDENCE_BY_CELL[(surface, dimension)]),
        }


def test_scorecard_v2_accepts_design_generated_ordered_duplicate_values() -> None:
    scorecard = passing_scorecard(duplicate_evidence_values=True)
    first_cell = scorecard["cells"][0]
    assert first_cell["evidence"][0]["next_actions"] == [
        "Close the shared bounded preview action.",
        "Close the shared bounded preview action.",
    ]
    assert first_cell["next_actions"] == [
        "Close the shared bounded preview action."
    ]
    assert first_cell["flagship_gaps"] == [
        "Shared evidence has not reached the stable bar"
    ] * len(first_cell["evidence"])
    validate_scorecard(scorecard)


@pytest.mark.parametrize(
    "case",
    [
        "legacy_contract",
        "unknown_top_field",
        "bare_cell",
        "arbitrary_matrix",
        "cell_sequence_drift",
        "owner_map_drift",
        "journey_dependency_drift",
        "evidence_dependency_drift",
        "repeated_dependency_row_substitution",
        "cell_score_drift",
        "unknown_evidence_field",
        "missing_bounded_owner",
        "unresolved_bounded_owner",
        "missing_next_action",
        "preview_failure",
        "missing_stable_failure",
        "evidence_id_drift",
        "preview_owner_drift",
        "summary_drift",
        "stable_alias_lie",
        "top_gap_drift",
        "unresolved_source_status",
        "noncanonical_evidence_time",
        "nonportable_evidence_path",
        "authority_alias_drift",
        "missing_preview_evidence",
        "preview_proof_substitution",
        "score_three_missing_candidate_evidence",
        "score_three_source_proof_substitution",
        "score_three_preview_state",
        "score_three_preview_failure",
    ],
)
def test_scorecard_v2_rejects_hand_shaped_or_contradictory_evidence(case: str) -> None:
    scorecard = passing_scorecard(stable=case.startswith("score_three_"))
    first_cell = scorecard["cells"][0]
    first_row = first_cell["evidence"][0]

    if case == "legacy_contract":
        scorecard["contract_version"] = 1
    elif case == "unknown_top_field":
        scorecard["claimed_ready"] = True
    elif case == "bare_cell":
        scorecard["cells"][0] = {
            "surface_id": first_cell["surface_id"],
            "dimension_id": first_cell["dimension_id"],
            "score": 2,
        }
    elif case == "arbitrary_matrix":
        scorecard["required_surfaces"][0] = "invented_surface"
    elif case == "cell_sequence_drift":
        scorecard["cells"][0], scorecard["cells"][1] = (
            scorecard["cells"][1],
            scorecard["cells"][0],
        )
    elif case == "owner_map_drift":
        first_cell["owners"] = ["chummer6-release"]
    elif case == "journey_dependency_drift":
        first_cell["journey_ids"].reverse()
        first_cell["evidence"][:2] = reversed(first_cell["evidence"][:2])
    elif case == "evidence_dependency_drift":
        first_cell["evidence_ids"].reverse()
        first_cell["evidence"][2:] = reversed(first_cell["evidence"][2:])
    elif case == "repeated_dependency_row_substitution":
        repeated = next(
            cell
            for cell in scorecard["cells"][1:]
            if "install_claim_restore_continue" in cell["journey_ids"]
        )
        repeated["evidence"][0]["path"] = "evidence/substituted-journeys.json"
    elif case == "cell_score_drift":
        first_cell["score"] = 3
    elif case == "unknown_evidence_field":
        first_row["claimed_valid"] = True
    elif case == "missing_bounded_owner":
        first_row["bounded_owner"] = ""
    elif case == "unresolved_bounded_owner":
        first_row["bounded_owner"] = "todo"
    elif case == "missing_next_action":
        first_row["next_actions"] = []
    elif case == "preview_failure":
        first_row["preview_failure"] = "Preview proof is still blocked."
    elif case == "missing_stable_failure":
        first_row["failure"] = ""
    elif case == "evidence_id_drift":
        first_row["id"] = "unbound_evidence"
    elif case == "preview_owner_drift":
        first_cell["preview_owners"] = ["different_owner"]
    elif case == "summary_drift":
        scorecard["summary"]["score_2_count"] = 35
    elif case == "stable_alias_lie":
        scorecard["status"] = "pass"
        scorecard["stable_status"] = "pass"
        scorecard["verdict"] = "CAMPAIGN_OPERABILITY_READY"
        scorecard["stable_verdict"] = "CAMPAIGN_OPERABILITY_READY"
    elif case == "top_gap_drift":
        scorecard["flagship_gaps"] = []
        scorecard["failures"] = []
    elif case == "unresolved_source_status":
        first_row["source_status"] = "missing_or_blocked"
    elif case == "noncanonical_evidence_time":
        first_row["generated_at"] = "2026-07-20T22:04:00+00:00"
    elif case == "nonportable_evidence_path":
        first_row["path"] = "/tmp/hand-shaped.json"
    elif case == "authority_alias_drift":
        scorecard["releaseVersion"] = "run-same-version-shadow"
    elif case == "missing_preview_evidence":
        first_row["preview_evidence"] = None
    elif case == "preview_proof_substitution":
        first_row["preview_evidence"]["proof"]["bounded_owner"] = "different_owner"
    elif case == "score_three_missing_candidate_evidence":
        del first_row["candidate_evidence"]
    elif case == "score_three_source_proof_substitution":
        first_row["candidate_evidence"]["source_receipt_sha256"] = (
            first_cell["evidence"][len(first_cell["journey_ids"])]["source_sha256"]
        )
    elif case == "score_three_preview_state":
        first_row["bounded_owner"] = "invented_owner"
    elif case == "score_three_preview_failure":
        first_row["preview_failure"] = "Preview proof is still blocked."
    else:  # pragma: no cover - guards the test table itself
        raise AssertionError(case)

    with pytest.raises(AuthorityError):
        validate_scorecard(scorecard)


def convergence_receipt(manifest_path: Path, seed: Path) -> dict[str, object]:
    snapshot = json.loads((seed / "SNAPSHOT.json").read_text(encoding="utf-8"))
    decision_sha = digest(seed / "RELEASE_DECISION.json")
    truth = {
        "contractName": "chummer.release-truth-projection/v1",
        "releaseVersion": snapshot["releaseVersion"],
        "channel": snapshot["channel"],
        "releaseStatus": snapshot["status"],
        "rolloutState": snapshot["rolloutState"],
        "supportabilityState": snapshot["supportabilityState"],
        "availablePlatforms": snapshot["availablePlatforms"],
        "primaryHeadByPlatform": snapshot["primaryHeadByPlatform"],
        "artifactCount": snapshot["artifactCount"],
        "downloadAccessPosture": snapshot["downloadAccessPosture"],
        "knownIssueSummary": snapshot["knownIssueSummary"],
        "manifestSha256": digest(manifest_path),
        "registryCommit": COMMIT,
        "releaseDecisionStatus": "review_required",
        "releaseDecisionSha256": decision_sha,
    }
    compared = [
        "releaseVersion",
        "channel",
        "releaseStatus",
        "rolloutState",
        "supportabilityState",
        "availablePlatforms",
        "primaryHeadByPlatform",
        "artifactCount",
        "downloadAccessPosture",
        "knownIssueSummary",
        "manifestSha256",
        "registryCommit",
        "releaseDecisionStatus",
        "releaseDecisionSha256",
    ]
    return {
        "contractName": "chummer.live-release-convergence/v1",
        "contractVersion": 1,
        "generatedAtUtc": "2026-07-20T22:07:00Z",
        "status": "pass",
        "mismatchCount": 0,
        "failureCount": 0,
        "mismatches": [],
        "failures": [],
        "authorityRoute": CURRENT_RELEASE_AUTHORITY_ROUTE,
        "checkedRouteCount": len(CURRENT_RELEASE_CONVERGENCE_ROUTES) + 1,
        "checkedRoutes": sorted(
            CURRENT_RELEASE_CONVERGENCE_ROUTES
            + ("/downloads/install/avalonia-osx-arm64-installer",)
        ),
        "comparedFields": compared,
        "releaseTruth": truth,
        "manifestSha256": digest(manifest_path),
        "releaseDecisionStatus": "review_required",
        "releaseDecisionSha256": decision_sha,
        "authoritySnapshotSha256": digest(seed / "SNAPSHOT.json"),
    }


def preview_materialize_command(
    *,
    manifest_path: Path,
    seed: Path,
    output: Path,
    scorecard_path: Path,
    convergence_path: Path,
    generated_at: str = "2026-07-20T22:08:00Z",
) -> list[str]:
    scope_path = manifest_path.parent / SCOPE_FILE_NAME
    return [
        sys.executable,
        str(MATERIALIZE),
        "--manifest",
        str(manifest_path),
        "--release-scope-decision",
        str(scope_path),
        "--expected-release-scope-decision-sha256",
        digest(scope_path),
        "--output-dir",
        str(output),
        "--registry-commit",
        COMMIT,
        "--decision-status",
        "preview_ready",
        "--generated-at",
        generated_at,
        "--next-action",
        "Monitor bounded preview support.",
        "--scorecard",
        str(scorecard_path),
        "--convergence",
        str(convergence_path),
        "--predecessor-current",
        str(seed / "CURRENT.json"),
        "--predecessor-snapshot",
        str(seed / "SNAPSHOT.json"),
        "--predecessor-decision",
        str(seed / "RELEASE_DECISION.json"),
    ]


@pytest.mark.parametrize("case", ["missing_default_route", "generation_only_routes"])
def test_preview_ready_rejects_incomplete_current_route_denominator(
    tmp_path: Path,
    case: str,
) -> None:
    manifest_path, seed = materialize_seed(tmp_path, ready_posture=True)
    scorecard_path = tmp_path / "scorecard.json"
    convergence_path = tmp_path / "convergence.json"
    write_json(scorecard_path, passing_scorecard_for_authority(manifest_path, seed))
    receipt = convergence_receipt(manifest_path, seed)
    if case == "missing_default_route":
        receipt["checkedRoutes"].remove("/help")
    else:
        receipt["checkedRoutes"] = [
            "/api/public/release-truth/g/run-20260720-220000",
            "/downloads/g/run-20260720-220000/releases.json",
        ]
    receipt["checkedRouteCount"] = len(receipt["checkedRoutes"])
    write_json(convergence_path, receipt)

    completed = subprocess.run(
        preview_materialize_command(
            manifest_path=manifest_path,
            seed=seed,
            output=tmp_path / "ready",
            scorecard_path=scorecard_path,
            convergence_path=convergence_path,
        ),
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 1
    assert "missing canonical CURRENT routes" in completed.stderr
    assert not (tmp_path / "ready").exists()


def test_preview_ready_rejects_non_current_authority_route(tmp_path: Path) -> None:
    manifest_path, seed = materialize_seed(tmp_path, ready_posture=True)
    scorecard_path = tmp_path / "scorecard.json"
    convergence_path = tmp_path / "convergence.json"
    write_json(scorecard_path, passing_scorecard_for_authority(manifest_path, seed))
    receipt = convergence_receipt(manifest_path, seed)
    receipt["authorityRoute"] = (
        "/api/v1/public/release-truth/g/run-20260720-220000"
    )
    write_json(convergence_path, receipt)

    completed = subprocess.run(
        preview_materialize_command(
            manifest_path=manifest_path,
            seed=seed,
            output=tmp_path / "ready",
            scorecard_path=scorecard_path,
            convergence_path=convergence_path,
        ),
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 1
    assert "exact CURRENT release-truth route" in completed.stderr


@pytest.mark.parametrize("install_route", [None, "/downloads/install/unbound-installer"])
def test_preview_ready_requires_one_artifact_bound_current_install_route(
    tmp_path: Path,
    install_route: str | None,
) -> None:
    manifest_path, seed = materialize_seed(tmp_path, ready_posture=True)
    scorecard_path = tmp_path / "scorecard.json"
    convergence_path = tmp_path / "convergence.json"
    write_json(scorecard_path, passing_scorecard_for_authority(manifest_path, seed))
    receipt = convergence_receipt(manifest_path, seed)
    receipt["checkedRoutes"].remove(
        "/downloads/install/avalonia-osx-arm64-installer"
    )
    if install_route is not None:
        receipt["checkedRoutes"].append(install_route)
        receipt["checkedRoutes"].sort()
    receipt["checkedRouteCount"] = len(receipt["checkedRoutes"])
    write_json(convergence_path, receipt)

    completed = subprocess.run(
        preview_materialize_command(
            manifest_path=manifest_path,
            seed=seed,
            output=tmp_path / "ready",
            scorecard_path=scorecard_path,
            convergence_path=convergence_path,
        ),
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 1
    assert "exactly one artifact-bound CURRENT install route" in completed.stderr


@pytest.mark.parametrize(
    ("case", "scorecard_time", "convergence_time", "successor_time", "message"),
    [
        (
            "stale",
            "2026-07-20T22:06:00Z",
            "2026-07-20T22:07:00Z",
            "2026-07-21T22:08:00Z",
            "24-hour successor proof age budget",
        ),
        (
            "future",
            "2026-07-20T22:13:01Z",
            "2026-07-20T22:07:00Z",
            "2026-07-20T22:08:00Z",
            "five-minute successor clock-skew allowance",
        ),
        (
            "before_predecessor",
            "2026-07-20T22:04:59Z",
            "2026-07-20T22:07:00Z",
            "2026-07-20T22:08:00Z",
            "must not predate the manifest or review predecessor",
        ),
        (
            "noncanonical_scorecard",
            "2026-07-20T22:06:00+00:00",
            "2026-07-20T22:07:00Z",
            "2026-07-20T22:08:00Z",
            "canonical UTC seconds",
        ),
        (
            "noncanonical_convergence",
            "2026-07-20T22:06:00Z",
            "2026-07-20T22:07:00.000Z",
            "2026-07-20T22:08:00Z",
            "canonical UTC seconds",
        ),
        (
            "noncanonical_successor",
            "2026-07-20T22:06:00Z",
            "2026-07-20T22:07:00Z",
            "2026-07-20T22:08:00+00:00",
            "canonical UTC seconds",
        ),
    ],
)
def test_preview_ready_rejects_invalid_proof_chronology(
    tmp_path: Path,
    case: str,
    scorecard_time: str,
    convergence_time: str,
    successor_time: str,
    message: str,
) -> None:
    del case
    manifest_path, seed = materialize_seed(tmp_path, ready_posture=True)
    scorecard_path = tmp_path / "scorecard.json"
    convergence_path = tmp_path / "convergence.json"
    scorecard = passing_scorecard_for_authority(manifest_path, seed)
    scorecard["generated_at_utc"] = scorecard_time
    receipt = convergence_receipt(manifest_path, seed)
    receipt["generatedAtUtc"] = convergence_time
    write_json(scorecard_path, scorecard)
    write_json(convergence_path, receipt)

    completed = subprocess.run(
        preview_materialize_command(
            manifest_path=manifest_path,
            seed=seed,
            output=tmp_path / "ready",
            scorecard_path=scorecard_path,
            convergence_path=convergence_path,
            generated_at=successor_time,
        ),
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 1
    assert message in completed.stderr
    assert not (tmp_path / "ready").exists()


def test_preview_ready_rejects_review_predecessor_older_than_manifest(
    tmp_path: Path,
) -> None:
    manifest_path, seed = materialize_seed(
        tmp_path,
        ready_posture=True,
        generated_at="2026-07-20T21:59:59Z",
    )
    scorecard_path = tmp_path / "scorecard.json"
    convergence_path = tmp_path / "convergence.json"
    write_json(scorecard_path, passing_scorecard_for_authority(manifest_path, seed))
    write_json(convergence_path, convergence_receipt(manifest_path, seed))

    completed = subprocess.run(
        preview_materialize_command(
            manifest_path=manifest_path,
            seed=seed,
            output=tmp_path / "ready",
            scorecard_path=scorecard_path,
            convergence_path=convergence_path,
        ),
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 1
    assert "review predecessor generatedAt must not predate the manifest" in completed.stderr


def test_preview_ready_requires_and_verifies_full_predecessor_proof_closure(
    tmp_path: Path,
) -> None:
    manifest_path, seed = materialize_seed(tmp_path, ready_posture=True)
    scorecard_path = tmp_path / "scorecard.json"
    convergence_path = tmp_path / "convergence.json"
    write_json(scorecard_path, passing_scorecard_for_authority(manifest_path, seed))
    write_json(convergence_path, convergence_receipt(manifest_path, seed))
    ready = tmp_path / "ready"
    command = [
        sys.executable,
        str(MATERIALIZE),
        "--manifest",
        str(manifest_path),
        "--release-scope-decision",
        str(manifest_path.parent / SCOPE_FILE_NAME),
        "--expected-release-scope-decision-sha256",
        digest(manifest_path.parent / SCOPE_FILE_NAME),
        "--output-dir",
        str(ready),
        "--registry-commit",
        COMMIT,
        "--decision-status",
        "preview_ready",
        "--generated-at",
        "2026-07-20T22:08:00Z",
        "--next-action",
        "Monitor bounded preview support.",
        "--scorecard",
        str(scorecard_path),
        "--convergence",
        str(convergence_path),
        "--predecessor-current",
        str(seed / "CURRENT.json"),
        "--predecessor-snapshot",
        str(seed / "SNAPSHOT.json"),
        "--predecessor-decision",
        str(seed / "RELEASE_DECISION.json"),
    ]
    completed = subprocess.run(command, text=True, capture_output=True, check=False)
    assert completed.returncode == 0, completed.stderr
    decision = json.loads((ready / "RELEASE_DECISION.json").read_text(encoding="utf-8"))
    assert decision["verdict"] == "PREVIEW_READY"
    assert decision["authoritySnapshotSha256"] == digest(seed / "SNAPSHOT.json")
    assert decision["candidateDecisionSha256"] == digest(seed / "RELEASE_DECISION.json")
    assert decision["scorecardSha256"] == digest(scorecard_path)
    assert decision["convergenceSha256"] == digest(convergence_path)
    assert decision["blockingFindings"] == []

    verify = subprocess.run(
        verifier_command(manifest_path, ready)
        + [
            "--scorecard",
            str(scorecard_path),
            "--convergence",
            str(convergence_path),
            "--predecessor-current",
            str(seed / "CURRENT.json"),
            "--predecessor-snapshot",
            str(seed / "SNAPSHOT.json"),
            "--predecessor-decision",
            str(seed / "RELEASE_DECISION.json"),
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert verify.returncode == 0, verify.stderr
    assert json.loads(verify.stdout)["status"] == "preview_ready"

    no_proofs = subprocess.run(
        verifier_command(manifest_path, ready),
        text=True,
        capture_output=True,
        check=False,
    )
    assert no_proofs.returncode == 1
    assert "requires explicit proof" in no_proofs.stderr


def test_preview_ready_publish_request_requires_exact_predecessor_cas(
    tmp_path: Path,
) -> None:
    manifest_path, seed = materialize_seed(tmp_path, ready_posture=True)
    scorecard_path = tmp_path / "scorecard.json"
    convergence_path = tmp_path / "convergence.json"
    write_json(scorecard_path, passing_scorecard_for_authority(manifest_path, seed))
    write_json(convergence_path, convergence_receipt(manifest_path, seed))
    ready = tmp_path / "ready"
    materialized = subprocess.run(
        [
            sys.executable,
            str(MATERIALIZE),
            "--manifest",
            str(manifest_path),
            "--release-scope-decision",
            str(manifest_path.parent / SCOPE_FILE_NAME),
            "--expected-release-scope-decision-sha256",
            digest(manifest_path.parent / SCOPE_FILE_NAME),
            "--output-dir",
            str(ready),
            "--registry-commit",
            COMMIT,
            "--decision-status",
            "preview_ready",
            "--generated-at",
            "2026-07-20T22:08:00Z",
            "--next-action",
            "Monitor bounded preview support.",
            "--scorecard",
            str(scorecard_path),
            "--convergence",
            str(convergence_path),
            "--predecessor-current",
            str(seed / "CURRENT.json"),
            "--predecessor-snapshot",
            str(seed / "SNAPSHOT.json"),
            "--predecessor-decision",
            str(seed / "RELEASE_DECISION.json"),
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert materialized.returncode == 0, materialized.stderr
    expected = digest(seed / "SNAPSHOT.json")
    output = tmp_path / "publish-ready.json"
    command = [
        sys.executable,
        str(PUBLISH_REQUEST),
        "--manifest",
        str(manifest_path),
        "--release-scope-decision",
        str(manifest_path.parent / SCOPE_FILE_NAME),
        "--expected-release-scope-decision-sha256",
        digest(manifest_path.parent / SCOPE_FILE_NAME),
        "--current",
        str(ready / "CURRENT.json"),
        "--snapshot",
        str(ready / "SNAPSHOT.json"),
        "--decision",
        str(ready / "RELEASE_DECISION.json"),
        "--scorecard",
        str(scorecard_path),
        "--convergence",
        str(convergence_path),
        "--predecessor-current",
        str(seed / "CURRENT.json"),
        "--predecessor-snapshot",
        str(seed / "SNAPSHOT.json"),
        "--predecessor-decision",
        str(seed / "RELEASE_DECISION.json"),
        "--expected-current-snapshot-sha256",
        expected,
        "--output",
        str(output),
    ]
    completed = subprocess.run(command, text=True, capture_output=True, check=False)
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["expectedCurrentSnapshotSha256"] == expected
    assert base64.b64decode(payload["manifestBytes"], validate=True) == (
        manifest_path.read_bytes()
    )
    assert base64.b64decode(payload["releaseDecisionBytes"], validate=True) == (
        ready / "RELEASE_DECISION.json"
    ).read_bytes()

    wrong = command.copy()
    wrong[wrong.index(expected)] = "f" * 64
    wrong[wrong.index(str(output))] = str(tmp_path / "wrong.json")
    rejected = subprocess.run(wrong, text=True, capture_output=True, check=False)
    assert rejected.returncode == 1
    assert "exact predecessor" in rejected.stderr
    assert not (tmp_path / "wrong.json").exists()


def test_preview_ready_rejects_score_one_and_convergence_drift(tmp_path: Path) -> None:
    manifest_path, seed = materialize_seed(tmp_path, ready_posture=True)
    bad_scorecard = passing_scorecard_for_authority(manifest_path, seed)
    bad_scorecard["cells"][0]["score"] = 1
    bad_scorecard["summary"]["minimum_score"] = 1
    scorecard_path = tmp_path / "scorecard.json"
    convergence_path = tmp_path / "convergence.json"
    write_json(scorecard_path, bad_scorecard)
    receipt = convergence_receipt(manifest_path, seed)
    receipt["releaseDecisionSha256"] = "f" * 64
    write_json(convergence_path, receipt)
    completed = subprocess.run(
        [
            sys.executable,
            str(MATERIALIZE),
            "--manifest",
            str(manifest_path),
            "--release-scope-decision",
            str(manifest_path.parent / SCOPE_FILE_NAME),
            "--expected-release-scope-decision-sha256",
            digest(manifest_path.parent / SCOPE_FILE_NAME),
            "--output-dir",
            str(tmp_path / "ready"),
            "--registry-commit",
            COMMIT,
            "--decision-status",
            "preview_ready",
            "--generated-at",
            "2026-07-20T22:08:00Z",
            "--next-action",
            "Monitor bounded preview support.",
            "--scorecard",
            str(scorecard_path),
            "--convergence",
            str(convergence_path),
            "--predecessor-current",
            str(seed / "CURRENT.json"),
            "--predecessor-snapshot",
            str(seed / "SNAPSHOT.json"),
            "--predecessor-decision",
            str(seed / "RELEASE_DECISION.json"),
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 1
    assert "score 2 or 3" in completed.stderr
    assert not (tmp_path / "ready").exists()
