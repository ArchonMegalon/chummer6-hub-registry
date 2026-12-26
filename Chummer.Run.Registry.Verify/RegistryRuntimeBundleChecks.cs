using System.Net;
using System.Net.Http.Json;
using System.Security.Claims;
using System.Security.Cryptography;
using System.Text.Json;
using Chummer.Run.Contracts.Registry;
using Chummer.Run.Registry.Controllers;
using Chummer.Run.Registry.Services;
using Microsoft.AspNetCore.Authentication;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Mvc;
using Microsoft.AspNetCore.TestHost;
using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;

internal static class RegistryRuntimeBundleChecks
{
    private const string Owner = "synthetic-runtime-owner";
    private static int _checks;

    public static async Task RunAsync()
    {
        CheckReplacementLifecycle();
        CheckDistinctTuples();
        CheckLegacyMigrationAndRejection();
        CheckFileReload();
        CheckFormatFences();
        CheckContradictoryRestores();
        await CheckUndefinedHeads();
        Console.WriteLine($"Runtime bundle safety checks passed: {_checks} assertions.");
    }

    private static RuntimeBundleIssueRequest Request(string session, string scene, RuntimeBundleHeadKind head = RuntimeBundleHeadKind.Session) => new(
        SessionId: session, SceneId: scene, Head: head, SourceBundleVersion: "bundle-1",
        ProjectionFingerprint: "synthetic-projection-1", ProjectionVersion: 1, Ready: true,
        OfflineCapable: true, CollaborationMode: "hybrid", InvalidationSignals: ["projection:1"],
        IncludedEventTypes: ["reveal"], SupportedExchangeFormats: ["synthetic-format"],
        RequestedBy: Owner, OwnerId: Owner, RulesetId: "sr6", Visibility: ArtifactVisibilityModes.Public,
        Summary: "Identical content across distinct tuples");

    private static RuntimeBundleIssueRequest Next(RuntimeBundleIssueRequest request) => request with
    {
        SourceBundleVersion = "bundle-2", ProjectionFingerprint = "synthetic-projection-2"
    };

    private static void CheckReplacementLifecycle()
    {
        foreach (var state in new[] { HubArtifactState.Active, HubArtifactState.Deprecated, HubArtifactState.Delisted, HubArtifactState.BannedButRetained })
        foreach (string visibility in new[] { ArtifactVisibilityModes.Public, ArtifactVisibilityModes.Shared, ArtifactVisibilityModes.Private, ArtifactVisibilityModes.CampaignShared })
        foreach (bool summaryOnly in new[] { false, true })
        {
            var store = new HubArtifactStore();
            var request = Request("lifecycle-session", "lifecycle-scene") with { Visibility = visibility };
            var first = store.IssueRuntimeBundle(request);
            if (state != HubArtifactState.Active)
                store.ChangeState(first.Artifact.Id, new("synthetic-moderator", state, null, "Retain moderation reason"));
            var before = store.GetArtifact(first.Artifact.Id)!;
            bool restricted = state is HubArtifactState.Delisted or HubArtifactState.BannedButRetained;

            CheckReplay(store, request, first.Artifact.Id);
            Check(store.GetArtifact(first.Artifact.Id) == before, "identical issuance changed moderated metadata");
            if (restricted) CheckHidden(store, first.Artifact.Id);
            store = RoundTrip(store);
            CheckReplay(store, request, first.Artifact.Id);
            Check(store.GetArtifact(first.Artifact.Id) == before, "restored replay changed moderated metadata");
            if (restricted) CheckHidden(store, first.Artifact.Id);

            var change = summaryOnly ? request with { Summary = "Revised metadata only" } : Next(request);
            var replacement = store.IssueRuntimeBundle(change);
            var previous = store.GetArtifact(first.Artifact.Id)!;
            Check(replacement.CreatedNewArtifact && replacement.Artifact.Id != first.Artifact.Id,
                "changed content must create an immutable replacement");
            Check(replacement.Artifact.State == HubArtifactState.Active, "new artifact must retain the ordinary active lifecycle");
            Check(previous.State == (restricted ? state : HubArtifactState.Superseded), "replacement lifted a restriction or failed to supersede an active artifact");
            if (restricted)
            {
                Check(previous.StateReason == before.StateReason && previous.LifecycleChangedAtUtc == before.LifecycleChangedAtUtc,
                    "replacement erased moderation evidence");
                CheckHidden(store, previous.Id);
            }
            else if (visibility is ArtifactVisibilityModes.Public or ArtifactVisibilityModes.Shared)
                Check(RegistryReadAccess.IsPublic(previous), "ordinary superseded public artifacts must remain readable");
            if (visibility is ArtifactVisibilityModes.Private or ArtifactVisibilityModes.CampaignShared)
                CheckHidden(store, previous.Id);
            Check(previous.SupersededByArtifactId == replacement.Artifact.Id
                && replacement.Projection.PreviousArtifactId == previous.Id
                && replacement.Head.PreviousArtifactId == previous.Id, "replacement lost lineage");
            Check(previous.CreatedAtUtc == before.CreatedAtUtc && previous.RuntimeFingerprint == before.RuntimeFingerprint
                && previous.Version == before.Version && previous.Visibility == before.Visibility
                && previous.OwnerId == before.OwnerId && previous.ImmutableRetentionRequired, "replacement mutated retained content or authority");
            CheckReplay(store, change, replacement.Artifact.Id);

            store = RoundTrip(store);
            Check(store.GetArtifact(previous.Id) == previous, "restore changed retained metadata");
            CheckReplay(store, change, replacement.Artifact.Id);
            Check(store.GetRuntimeBundleHead(request.SessionId, request.SceneId, request.Head)?.CurrentArtifactId == replacement.Artifact.Id,
                "restore lost the replacement head");
            if (restricted)
            {
                CheckHidden(store, previous.Id);
                if (state == HubArtifactState.BannedButRetained)
                {
                    store.ChangeState(previous.Id, new("synthetic-moderator", HubArtifactState.Active, null, "Must not reactivate"));
                    Check(store.GetArtifact(previous.Id) == previous, "terminal ban changed after replacement and restore");
                }
            }
        }
    }

    private static void CheckDistinctTuples()
    {
        (string Session, string Scene)[] tuples =
        [
            ("session:a", "b"), ("session", "a:b"), ("session%3Aa", "b"), ("session", "a%3Ab"),
            ("session", "scene"), ("Session", "scene"), ("session", "Scene"),
            ("session:", ":scene"), ("session::", "scene"), ("session", "::scene")
        ];
        var store = new HubArtifactStore();
        var issued = new List<(RuntimeBundleIssueRequest Request, RuntimeBundleIssueResponse Response)>();
        foreach (var tuple in tuples)
        foreach (var head in Enum.GetValues<RuntimeBundleHeadKind>())
        {
            var request = Request(tuple.Session, tuple.Scene, head);
            var response = store.IssueRuntimeBundle(request);
            Check(response.CreatedNewArtifact && response.Projection.PreviousArtifactId is null && response.Head.PreviousArtifactId is null,
                "distinct tuple or head reused an identity or acquired another tuple's lineage");
            issued.Add((request, response));
        }
        Check(issued.Select(x => x.Response.Artifact.Id).Distinct(StringComparer.Ordinal).Count() == issued.Count,
            "distinct tuples shared an artifact");
        Check(issued.Select(x => x.Response.Head.BundleFamilyId).Distinct(StringComparer.Ordinal).Count() == tuples.Length,
            "delimiter, escape or case variants shared a public family ID");
        Check(store.GetRuntimeBundleHeads("session", "scene").BundleFamilyId == "runtime-family:session:scene",
            "ordinary public family ID changed");
        Check(store.GetRuntimeBundleHead("SESSION", "scene", RuntimeBundleHeadKind.Session) is null
            && store.GetRuntimeBundleHeads("SESSION", "scene").Heads.Count == 0, "unissued case variant resolved another tuple");

        for (int pass = 0; pass < 3; pass++)
        {
            if (pass == 1) store = RoundTrip(store);
            if (pass == 2)
            {
                var legacy = JsonRoundTrip(Legacy(store.ExportBackup()));
                store = new HubArtifactStore();
                store.RestoreBackup(legacy);
            }
            foreach (var (request, response) in issued)
            {
                Check(store.GetArtifact(response.Artifact.Id)?.State == HubArtifactState.Active, "another tuple superseded this artifact");
                Check(store.GetRuntimeBundleHead(" " + request.SessionId + " ", " " + request.SceneId + " ", request.Head)?.CurrentArtifactId == response.Artifact.Id,
                    "single-head lookup did not preserve the exact trimmed tuple");
                var list = store.GetRuntimeBundleHeads(request.SessionId, request.SceneId);
                Check(list.Heads.Count == Enum.GetValues<RuntimeBundleHeadKind>().Length
                    && list.Heads.Single(x => x.Head == request.Head).CurrentArtifactId == response.Artifact.Id,
                    "head list and single-head lookup disagree");
                Check(list.Heads.All(x => x.SessionId == request.SessionId && x.SceneId == request.SceneId), "head list leaked a different tuple");
                Check(store.GetRuntimeBundleArtifact(response.Artifact.Id)?.BundleFamilyId == list.BundleFamilyId,
                    "artifact and head family IDs disagree");
                CheckReplay(store, request, response.Artifact.Id);
            }
        }

        var target = issued[0];
        var replacement = store.IssueRuntimeBundle(Next(target.Request));
        Check(replacement.Projection.PreviousArtifactId == target.Response.Artifact.Id, "replacement crossed tuple boundaries");
        foreach (var item in issued.Skip(1))
            Check(store.GetArtifact(item.Response.Artifact.Id)?.State == HubArtifactState.Active, "replacement mutated another tuple or head");
        // A private tuple cannot be reached by changing delimiter placement or case.
        var privateRequest = Request("private:session", "scene") with { Visibility = ArtifactVisibilityModes.Private };
        var privateIssue = store.IssueRuntimeBundle(privateRequest);
        CheckHidden(store, privateIssue.Artifact.Id);
        Check(store.GetRuntimeBundleHead("private", "session:scene", privateRequest.Head) is null
            && store.GetRuntimeBundleHeads("Private:session", "scene").Heads.Count == 0, "alternate tuple reached private head identity");
    }

    private static void CheckLegacyMigrationAndRejection()
    {
        // Separate legacy stores can contain the same rendered family without ambiguous
        // history. Explicit tuple fields are sufficient to migrate their combined backup.
        var a = new HubArtifactStore();
        var b = new HubArtifactStore();
        var requestA = Request("legacy:a", "b");
        var requestB = Request("legacy", "a:b");
        var issueA = a.IssueRuntimeBundle(requestA);
        var issueB = b.IssueRuntimeBundle(requestB);
        var backupA = a.ExportBackup();
        var backupB = b.ExportBackup();
        var combined = Legacy(backupA with
        {
            Artifacts = backupA.Artifacts.Concat(backupB.Artifacts).ToArray(),
            RuntimeBundleArtifacts = backupA.RuntimeBundleArtifacts.Concat(backupB.RuntimeBundleArtifacts).ToArray(),
            RuntimeBundleHeads = backupA.RuntimeBundleHeads.Concat(backupB.RuntimeBundleHeads).ToArray()
        });
        Check(combined.RuntimeBundleHeads.Select(x => x.BundleFamilyId).Distinct().Count() == 1, "legacy collision fixture must collide");
        var restored = new HubArtifactStore();
        restored.RestoreBackup(JsonRoundTrip(combined));
        CheckReplay(restored, requestA, issueA.Artifact.Id);
        CheckReplay(restored, requestB, issueB.Artifact.Id);
        Check(restored.GetRuntimeBundleHeads(requestA.SessionId, requestA.SceneId).BundleFamilyId
            != restored.GetRuntimeBundleHeads(requestB.SessionId, requestB.SceneId).BundleFamilyId, "legacy restore failed to migrate family IDs");
        var migrated = restored.ExportBackup();
        foreach (var artifact in migrated.RuntimeBundleArtifacts)
            Check(migrated.RuntimeBundleHeads.Single(x => x.CurrentArtifactId == artifact.ArtifactId).BundleFamilyId == artifact.BundleFamilyId,
                "migration disagrees across backup projections");
        Check(Snapshot(RoundTrip(restored)) == Snapshot(restored), "canonical backup migration is not stable");

        RejectRestore(restored, combined with { RuntimeBundleHeads = combined.RuntimeBundleHeads.Append(combined.RuntimeBundleHeads[0]).ToArray() },
            "duplicate tuple heads");
        RejectRestore(restored, combined with
        {
            RuntimeBundleHeads = combined.RuntimeBundleHeads.Select(x => x.CurrentArtifactId == issueA.Artifact.Id
                ? x with { CurrentArtifactId = issueB.Artifact.Id } : x).ToArray()
        }, "head pointing at another tuple");
        RejectRestore(restored, combined with
        {
            RuntimeBundleArtifacts = combined.RuntimeBundleArtifacts.Select(x => x.ArtifactId == issueB.Artifact.Id
                ? x with { PreviousArtifactId = issueA.Artifact.Id } : x).ToArray(),
            RuntimeBundleHeads = combined.RuntimeBundleHeads.Where(x => x.CurrentArtifactId == issueB.Artifact.Id)
                .Select(x => x with { PreviousArtifactId = issueA.Artifact.Id }).ToArray()
        }, "legacy delimiter collision history");
        RejectRestore(restored, combined with
        {
            RuntimeBundleArtifacts = combined.RuntimeBundleArtifacts.Select(x => x with { BundleFamilyId = "runtime-family:unrelated:tuple" }).ToArray()
        }, "forged family ID");
        RejectRestore(restored, combined with
        {
            RuntimeBundleHeads = combined.RuntimeBundleHeads.Select(x => x with { SessionId = " " + x.SessionId }).ToArray()
        }, "noncanonical tuple");

        // Recreate the old OrdinalIgnoreCase overwrite with cross-case lineage.
        var caseStore = new HubArtifactStore();
        var lower = caseStore.IssueRuntimeBundle(Request("case", "scene"));
        var upper = caseStore.IssueRuntimeBundle(Request("Case", "scene"));
        var caseBackup = caseStore.ExportBackup();
        RejectRestore(restored, caseBackup with
        {
            RuntimeBundleArtifacts = caseBackup.RuntimeBundleArtifacts.Select(x => x.ArtifactId == upper.Artifact.Id
                ? x with { PreviousArtifactId = lower.Artifact.Id } : x).ToArray(),
            RuntimeBundleHeads = caseBackup.RuntimeBundleHeads.Where(x => x.CurrentArtifactId == upper.Artifact.Id)
                .Select(x => x with { PreviousArtifactId = lower.Artifact.Id }).ToArray()
        }, "legacy case collision history");
    }

    private static void CheckFileReload()
    {
        string root = Path.Combine(Path.GetTempPath(), "registry-runtime-safety", Guid.NewGuid().ToString("N"));
        string path = Path.Combine(root, "artifacts.json");
        var configuration = new ConfigurationBuilder().AddInMemoryCollection(new Dictionary<string, string?>
        {
            ["CHUMMER_REGISTRY_ARTIFACT_STORE_PATH"] = path
        }).Build();
        Directory.CreateDirectory(root);
        try
        {
            var seed = new HubArtifactStore();
            var bannedRequest = Request("reload:a", "b");
            var delistedRequest = Request("reload", "a:b");
            var banned = seed.IssueRuntimeBundle(bannedRequest);
            var delisted = seed.IssueRuntimeBundle(delistedRequest);
            seed.ChangeState(banned.Artifact.Id, new("synthetic-moderator", HubArtifactState.BannedButRetained, null, "Ban evidence"));
            seed.ChangeState(delisted.Artifact.Id, new("synthetic-moderator", HubArtifactState.Delisted, null, "Delist evidence"));
            // Exercise the file-backed legacy reader, then its combined-state writer.
            File.WriteAllText(path, JsonSerializer.Serialize(Legacy(seed.ExportBackup()), new JsonSerializerOptions(JsonSerializerDefaults.Web)));
            string expected;
            string bannedReplacementId;
            string delistedReplacementId;
            using (var store = new FileBackedHubArtifactStore(configuration))
            {
                CheckReplay(store, bannedRequest, banned.Artifact.Id);
                CheckReplay(store, delistedRequest, delisted.Artifact.Id);
                bannedReplacementId = store.IssueRuntimeBundle(Next(bannedRequest)).Artifact.Id;
                delistedReplacementId = store.IssueRuntimeBundle(Next(delistedRequest)).Artifact.Id;
                expected = Snapshot(store);
            }
            using (var store = new FileBackedHubArtifactStore(configuration))
            {
                Check(Snapshot(store) == expected, "file reload changed identities, restrictions, timestamps or replay counters");
                CheckHidden(store, banned.Artifact.Id);
                CheckHidden(store, delisted.Artifact.Id);
                Check(store.GetArtifact(banned.Artifact.Id)?.StateReason == "Ban evidence"
                    && store.GetArtifact(delisted.Artifact.Id)?.StateReason == "Delist evidence", "file reload lost restriction reasons");
                CheckReplay(store, Next(bannedRequest), bannedReplacementId);
                CheckReplay(store, Next(delistedRequest), delistedReplacementId);
                expected = Snapshot(store);
            }
            using (var store = new FileBackedHubArtifactStore(configuration))
                Check(Snapshot(store) == expected, "second file reload changed canonical state");
        }
        finally { Directory.Delete(root, recursive: true); }
    }

    private static void CheckReplay(IHubArtifactStore store, RuntimeBundleIssueRequest request, string expectedId)
    {
        int count = store.ExportBackup().Artifacts.Count;
        long replays = store.ExportBackup().RuntimeIssueIdempotentCount;
        var replay = store.IssueRuntimeBundle(request);
        Check(!replay.CreatedNewArtifact && replay.Artifact.Id == expectedId && replay.Head.CurrentArtifactId == expectedId,
            "identical request did not replay the exact tuple's artifact");
        Check(store.ExportBackup().Artifacts.Count == count && store.ExportBackup().RuntimeIssueIdempotentCount == replays + 1,
            "replay changed artifact count or failed to record replay");
    }

    private static IConfiguration Configuration(string path) => new ConfigurationBuilder()
        .AddInMemoryCollection(new Dictionary<string, string?> { ["CHUMMER_REGISTRY_ARTIFACT_STORE_PATH"] = path }).Build();

    private static void WriteEnvelope(string path, HubArtifactStoreBackupPackage backup, int schemaVersion)
    {
        var snapshot = new RegistryStateStore.Snapshot(backup, new([], []), new([]));
        var payload = JsonSerializer.SerializeToElement(snapshot, RegistryStateStore.Json);
        byte[] payloadBytes = JsonSerializer.SerializeToUtf8Bytes(payload, RegistryStateStore.Json);
        File.WriteAllBytes(path, JsonSerializer.SerializeToUtf8Bytes(new
        {
            ContractFamily = "registry_state_v1", SchemaVersion = schemaVersion, Generation = 7L,
            Sha256 = Convert.ToHexString(SHA256.HashData(payloadBytes)), Payload = payload
        }, RegistryStateStore.Json));
    }

    private static void CheckFormatFences()
    {
        (RuntimeBundleIssueRequest[] Requests, bool Fenced)[] fixtures =
        [
            ([Request("Ordinary", "Scene"), Request("ordinary-other", "scene", RuntimeBundleHeadKind.Mobile)], false),
            ([Request("escaped:session", "scene")], true),
            ([Request("session", "escaped:scene")], true),
            ([Request("escaped%3Asession", "scene")], true),
            ([Request("session", "escaped%3Ascene")], true),
            ([Request("case", "scene"), Request("Case", "scene")], true),
            ([Request("case", "scene"), Request("case", "Scene")], true),
            ([Request("case", "scene"), Request("Case", "scene", RuntimeBundleHeadKind.Offline)], true)
        ];
        string root = Path.Combine(Path.GetTempPath(), "registry-runtime-fences", Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(root);
        try
        {
            foreach (var (requests, fenced) in fixtures)
            {
                var seed = new HubArtifactStore();
                var issued = requests.Select(seed.IssueRuntimeBundle).ToArray();
                var backup = seed.ExportBackup();
                string family = fenced ? "hub_state_backup_v2" : "hub_state_backup_v1";
                // The old artifact reader accepts only hub_state_backup_v1; the old
                // combined reader accepts only registry_state_v1 with schemaVersion 1.
                Check(backup.ContractFamily == family, "backup lacks the required legacy-reader format fence");
                Check(Snapshot(RoundTrip(seed)) == Snapshot(seed), "fenced backup round trip changed runtime history");
                for (int input = 0; input < 3; input++)
                {
                    string path = Path.Combine(root, Guid.NewGuid().ToString("N") + ".json");
                    if (input == 2) WriteEnvelope(path, Legacy(backup), 1);
                    else File.WriteAllBytes(path, JsonSerializer.SerializeToUtf8Bytes(input == 0 ? backup : Legacy(backup), RegistryStateStore.Json));
                    byte[] importedBytes = File.ReadAllBytes(path);
                    string expected;
                    using (var store = new FileBackedHubArtifactStore(Configuration(path)))
                    {
                        Check(Snapshot(store) == Snapshot(seed), "legacy or fenced file import changed runtime identities");
                        Check(File.ReadAllBytes(path).SequenceEqual(importedBytes), "read-only import rewrote the state file");
                        for (int i = 0; i < requests.Length; i++) CheckReplay(store, requests[i], issued[i].Artifact.Id);
                        expected = Snapshot(store);
                    }
                    using (var document = JsonDocument.Parse(File.ReadAllBytes(path)))
                    {
                        Check(document.RootElement.GetProperty("contractFamily").GetString() == "registry_state_v1"
                            && document.RootElement.GetProperty("schemaVersion").GetInt32() == (fenced ? 2 : 1),
                            "combined state lacks the required legacy-reader format fence");
                        Check(document.RootElement.GetProperty("payload").GetProperty("artifacts").GetProperty("contractFamily").GetString() == family,
                            "combined state and artifact backup format fences disagree");
                    }
                    using var reloaded = new FileBackedHubArtifactStore(Configuration(path));
                    Check(Snapshot(reloaded) == expected, "fenced combined-state reload changed history or replay counters");
                    for (int i = 0; i < requests.Length; i++) CheckReplay(reloaded, requests[i], issued[i].Artifact.Id);
                }
                // A workflow can register and commit before the artifact participant.
                // Imported runtime identities still require the same forward fence.
                foreach (bool combined in new[] { false, true })
                {
                    string path = Path.Combine(root, Guid.NewGuid().ToString("N") + ".json");
                    if (combined) WriteEnvelope(path, Legacy(backup), 1);
                    else File.WriteAllBytes(path, JsonSerializer.SerializeToUtf8Bytes(Legacy(backup), RegistryStateStore.Json));
                    using (var state = new RegistryStateStore(Configuration(path)))
                    {
                        var drafts = new HubPublicationDraftService(state);
                        drafts.CreateDraft(new("rulepack", "synthetic-project", "sr6", "Title", "Summary", "Description", "synthetic-publisher"), Owner);
                    }
                    using var document = JsonDocument.Parse(File.ReadAllBytes(path));
                    Check(document.RootElement.GetProperty("schemaVersion").GetInt32() == (fenced ? 2 : 1),
                        "workflow-only commit failed to fence imported runtime identities");
                    using var reloaded = new FileBackedHubArtifactStore(Configuration(path));
                    Check(Snapshot(reloaded) == Snapshot(seed), "workflow-only commit changed runtime history");
                }
            }
            foreach (var additional in new[] { Request("Case", "scene"), Request("escaped:case", "scene") })
            {
                string path = Path.Combine(root, Guid.NewGuid().ToString("N") + ".json");
                var ordinary = Request("case", "scene");
                string currentId;
                string additionalId;
                using (var store = new FileBackedHubArtifactStore(Configuration(path)))
                {
                    store.IssueRuntimeBundle(ordinary);
                    currentId = store.IssueRuntimeBundle(Next(ordinary)).Artifact.Id;
                    using (var before = JsonDocument.Parse(File.ReadAllBytes(path)))
                        Check(before.RootElement.GetProperty("schemaVersion").GetInt32() == 1, "ordinary runtime history was needlessly fenced");
                    var issued = store.IssueRuntimeBundle(additional);
                    additionalId = issued.Artifact.Id;
                    Check(issued.Projection.PreviousArtifactId is null, "new tuple acquired ordinary history during the format transition");
                    using var after = JsonDocument.Parse(File.ReadAllBytes(path));
                    Check(after.RootElement.GetProperty("schemaVersion").GetInt32() == 2
                        && store.ExportBackup().ContractFamily == "hub_state_backup_v2", "issuance failed to advance the on-disk format fence");
                }
                using var reloaded = new FileBackedHubArtifactStore(Configuration(path));
                Check(reloaded.ExportBackup().Artifacts.Count == 3, "format transition lost retained runtime history");
                CheckReplay(reloaded, Next(ordinary), currentId);
                CheckReplay(reloaded, additional, additionalId);
            }
        }
        finally { Directory.Delete(root, recursive: true); }
    }

    private static IEnumerable<(string Scenario, HubArtifactStoreBackupPackage Backup)> Contradictions(HubArtifactStoreBackupPackage backup)
    {
        var head = backup.RuntimeBundleHeads.Single();
        var projection = backup.RuntimeBundleArtifacts.Single(x => x.ArtifactId == head.CurrentArtifactId);
        var first = backup.RuntimeBundleArtifacts.Single(x => x.PreviousArtifactId is null);
        (string Name, Func<HubArtifactStoreRuntimeBundleHeadSnapshot, HubArtifactStoreRuntimeBundleHeadSnapshot> Change)[] headChanges =
        [
            ("current version", x => x with { CurrentVersion = "wrong" }),
            ("source version", x => x with { SourceBundleVersion = "wrong" }),
            ("fingerprint", x => x with { ProjectionFingerprint = "wrong" }),
            ("projection version", x => x with { ProjectionVersion = x.ProjectionVersion + 1 }),
            ("readiness", x => x with { Ready = !x.Ready }),
            ("offline support", x => x with { OfflineCapable = !x.OfflineCapable }),
            ("collaboration", x => x with { CollaborationMode = "wrong" }),
            ("exchange formats", x => x with { SupportedExchangeFormats = ["wrong"] }),
            ("issuance time", x => x with { IssuedAtUtc = x.IssuedAtUtc.AddSeconds(1) }),
            ("previous artifact", x => x with { PreviousArtifactId = null }),
            ("undefined head", x => x with { Head = (RuntimeBundleHeadKind)99 })
        ];
        foreach (var (name, change) in headChanges)
            yield return ("head " + name, backup with { RuntimeBundleHeads = [change(head)] });

        (string Name, Func<HubArtifactStoreRuntimeBundleArtifactSnapshot, HubArtifactStoreRuntimeBundleArtifactSnapshot> Change)[] projectionChanges =
        [
            ("source version", x => x with { SourceBundleVersion = "wrong" }),
            ("fingerprint", x => x with { ProjectionFingerprint = "wrong" }),
            ("projection version", x => x with { ProjectionVersion = x.ProjectionVersion + 1 }),
            ("readiness", x => x with { Ready = !x.Ready }),
            ("offline support", x => x with { OfflineCapable = !x.OfflineCapable }),
            ("collaboration", x => x with { CollaborationMode = "wrong" }),
            ("exchange formats", x => x with { SupportedExchangeFormats = ["wrong"] }),
            ("issuance time", x => x with { IssuedAtUtc = x.IssuedAtUtc.AddSeconds(1) }),
            ("previous artifact", x => x with { PreviousArtifactId = "missing" }),
            ("undefined head", x => x with { Head = (RuntimeBundleHeadKind)(-1) })
        ];
        foreach (var (name, change) in projectionChanges)
            yield return ("projection " + name, backup with
            {
                RuntimeBundleArtifacts = backup.RuntimeBundleArtifacts.Select(x => x.ArtifactId == projection.ArtifactId ? change(x) : x).ToArray()
            });

        foreach (var historical in backup.RuntimeBundleArtifacts)
        {
            yield return ("retained metadata fingerprint", backup with
            {
                Artifacts = backup.Artifacts.Select(x => x.Id == historical.ArtifactId ? x with { RuntimeFingerprint = "wrong" } : x).ToArray()
            });
            yield return ("retained metadata version", backup with
            {
                Artifacts = backup.Artifacts.Select(x => x.Id == historical.ArtifactId ? x with { Version = "wrong" } : x).ToArray()
            });
            yield return ("retained metadata issuance time", backup with
            {
                Artifacts = backup.Artifacts.Select(x => x.Id == historical.ArtifactId ? x with { CreatedAtUtc = x.CreatedAtUtc.AddSeconds(1) } : x).ToArray()
            });
        }
        yield return ("matching head/projection with forged fingerprint", backup with
        {
            RuntimeBundleHeads = [head with { ProjectionFingerprint = "wrong" }],
            RuntimeBundleArtifacts = backup.RuntimeBundleArtifacts.Select(x => x.ArtifactId == projection.ArtifactId
                ? x with { ProjectionFingerprint = "wrong" } : x).ToArray()
        });
        yield return ("self cycle", backup with
        {
            RuntimeBundleHeads = [head with { PreviousArtifactId = head.CurrentArtifactId.ToUpperInvariant() }],
            RuntimeBundleArtifacts = backup.RuntimeBundleArtifacts.Select(x => x.ArtifactId == projection.ArtifactId
                ? x with { PreviousArtifactId = x.ArtifactId.ToUpperInvariant() } : x).ToArray()
        });
        yield return ("multi-node cycle", backup with
        {
            RuntimeBundleArtifacts = backup.RuntimeBundleArtifacts.Select(x => x.ArtifactId == first.ArtifactId
                ? x with { PreviousArtifactId = head.CurrentArtifactId } : x).ToArray()
        });
        yield return ("retained cycle", backup with
        {
            RuntimeBundleHeads = [head with { PreviousArtifactId = null }],
            RuntimeBundleArtifacts = backup.RuntimeBundleArtifacts.Select(x => x.ArtifactId == first.ArtifactId
                ? x with { PreviousArtifactId = projection.PreviousArtifactId }
                : x.ArtifactId == projection.ArtifactId ? x with { PreviousArtifactId = null } : x).ToArray()
        });
    }

    private static void CheckContradictoryRestores()
    {
        string root = Path.Combine(Path.GetTempPath(), "registry-runtime-restore", Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(root);
        try
        {
            foreach (string session in new[] { "ordinary", "escaped:session" })
            {
                var seed = new HubArtifactStore();
                var request = Request(session, "scene");
                var first = seed.IssueRuntimeBundle(request);
                seed.IssueRuntimeBundle(Next(request));
                seed.IssueRuntimeBundle(request with { SourceBundleVersion = "bundle-3", ProjectionFingerprint = "synthetic-projection-3" });
                // Moderation replacement links are independent of runtime lineage. The
                // existing contract allows an explicit replacement outside this tuple.
                seed.ChangeState(first.Artifact.Id, new("synthetic-moderator", HubArtifactState.Superseded, "external-replacement", "Manual replacement"));
                Check(seed.GetArtifact(first.Artifact.Id)?.SupersededByArtifactId == "external-replacement", "moderation replacement fixture was not applied");
                var backup = seed.ExportBackup();
                Check(Snapshot(RoundTrip(seed)) == Snapshot(seed), "supported moderation replacement failed round trip");
                string path = Path.Combine(root, Guid.NewGuid().ToString("N") + ".json");
                string corruptPath = Path.Combine(root, "corrupt.json");
                using (var store = new FileBackedHubArtifactStore(Configuration(path)))
                {
                    store.RestoreBackup(backup);
                    foreach (var (scenario, invalid) in Contradictions(backup))
                    foreach (bool legacy in new[] { false, true })
                    {
                        var input = legacy ? Legacy(invalid) : invalid;
                        RejectRestore(seed, input, scenario);
                        RejectRestore(store, input, scenario, path);
                        // A correct envelope checksum must not hide contradictory data.
                        WriteEnvelope(corruptPath, input, legacy || input.ContractFamily == "hub_state_backup_v1" ? 1 : 2);
                        RejectFileOpen(corruptPath, scenario);
                        File.WriteAllBytes(corruptPath, JsonSerializer.SerializeToUtf8Bytes(input, RegistryStateStore.Json));
                        RejectFileOpen(corruptPath, scenario);
                    }
                    Check(Snapshot(store) == Snapshot(seed), "rejected restores changed durable state");
                }
                using var reloaded = new FileBackedHubArtifactStore(Configuration(path));
                Check(Snapshot(reloaded) == Snapshot(seed), "rejection changed the committed state after restart");
            }
        }
        finally { Directory.Delete(root, recursive: true); }
    }

    private static void RejectFileOpen(string path, string scenario)
    {
        byte[] before = File.ReadAllBytes(path);
        try { using var unexpected = new FileBackedHubArtifactStore(Configuration(path)); }
        catch (InvalidDataException)
        {
            Check(File.ReadAllBytes(path).SequenceEqual(before), "rejected file load changed bytes: " + scenario);
            return;
        }
        throw new InvalidOperationException("Contradictory file was accepted: " + scenario);
    }

    private static async Task CheckUndefinedHeads()
    {
        string root = Path.Combine(Path.GetTempPath(), "registry-runtime-heads", Guid.NewGuid().ToString("N"));
        string path = Path.Combine(root, "artifacts.json");
        Directory.CreateDirectory(root);
        try
        {
            var seed = new HubArtifactStore();
            seed.IssueRuntimeBundle(Request("seed", "scene"));
            using (var store = new FileBackedHubArtifactStore(Configuration(path)))
            {
                store.RestoreBackup(seed.ExportBackup());
                using var host = await new HostBuilder()
                    .ConfigureWebHost(web => web.UseTestServer()
                        .ConfigureAppConfiguration((_, config) => config.AddInMemoryCollection(new Dictionary<string, string?>
                        {
                            [RegistryAuthorization.PrimaryApiKeyConfigKey] = "synthetic-runtime-test-key"
                        }))
                        .ConfigureServices(services =>
                        {
                            services.AddSingleton<IHubArtifactStore>(store);
                            services.AddSingleton<IReleaseChannelManifestStore>(new FileReleaseChannelManifestStore(new ConfigurationBuilder().Build()));
                            services.AddAuthentication(RegistryAuthorization.Scheme)
                                .AddScheme<AuthenticationSchemeOptions, RegistryControlApiKeyAuthenticationHandler>(RegistryAuthorization.Scheme, _ => { });
                            services.AddAuthorization(options => options.AddPolicy(RegistryAuthorization.ControlPolicy,
                                policy => policy.AddAuthenticationSchemes(RegistryAuthorization.Scheme)
                                    .RequireAuthenticatedUser().RequireClaim("scope", RegistryAuthorization.ControlPolicy)));
                            services.AddControllers().AddApplicationPart(typeof(HubRegistryController).Assembly);
                        })
                        .Configure(app =>
                        {
                            app.UseRouting();
                            app.UseAuthentication();
                            app.UseAuthorization();
                            app.UseEndpoints(endpoints => endpoints.MapControllers());
                        }))
                    .StartAsync();
                using var client = host.GetTestClient();
                using (var unauthorized = await client.PostAsJsonAsync("/api/v1/registry/runtime-bundles/issue", Request("http", "scene")))
                    Check(unauthorized.StatusCode == HttpStatusCode.Unauthorized, "runtime issuance lost its control authorization");
                client.DefaultRequestHeaders.Add(RegistryAuthorization.HeaderName, "synthetic-runtime-test-key");
                foreach (int value in new[] { -1, 3, 99, int.MaxValue })
                {
                    var request = Request("http", "scene", (RuntimeBundleHeadKind)value);
                    RejectIssue(seed, request);
                    RejectIssue(store, request, path);
                    string before = Snapshot(store);
                    byte[] bytes = File.ReadAllBytes(path);
                    using var response = await client.PostAsJsonAsync("/api/v1/registry/runtime-bundles/issue", request);
                    Check(response.StatusCode == HttpStatusCode.BadRequest, "HTTP numeric undefined head was not rejected");
                    using var lookup = await client.GetAsync($"/api/v1/registry/runtime-bundles/heads/http/scene/{value}");
                    Check(lookup.StatusCode == HttpStatusCode.BadRequest, "HTTP numeric undefined lookup head was not rejected");
                    Check(Snapshot(store) == before && File.ReadAllBytes(path).SequenceEqual(bytes),
                        "HTTP invalid head changed memory, counters or committed bytes");
                }
                foreach (var head in Enum.GetValues<RuntimeBundleHeadKind>())
                {
                    var request = Request("http", "scene", head);
                    using var response = await client.PostAsJsonAsync("/api/v1/registry/runtime-bundles/issue", request);
                    Check(response.StatusCode == HttpStatusCode.Created, "defined numeric head no longer issues over HTTP");
                    var issued = (await response.Content.ReadFromJsonAsync<RuntimeBundleIssueResponse>())!;
                    Check(issued.Head.Head == head && issued.Head.CurrentArtifactId == issued.Artifact.Id
                        && issued.Artifact == store.GetArtifact(issued.Artifact.Id),
                        "HTTP round trip lost the current head or full artifact metadata");
                    CheckReplay(store, request, issued.Artifact.Id);
                }
            }
            using var reloaded = new FileBackedHubArtifactStore(Configuration(path));
            Check(reloaded.ExportBackup().RuntimeBundleHeads.Count == 4, "HTTP rejections or valid requests changed durable head count");
            foreach (var head in Enum.GetValues<RuntimeBundleHeadKind>())
            {
                var projection = reloaded.GetRuntimeBundleHead("http", "scene", head)!;
                CheckReplay(reloaded, Request("http", "scene", head), projection.CurrentArtifactId);
            }
        }
        finally { Directory.Delete(root, recursive: true); }
    }

    private static void RejectIssue(IHubArtifactStore store, RuntimeBundleIssueRequest request, string? path = null)
    {
        string before = Snapshot(store);
        byte[]? bytes = path is null ? null : File.ReadAllBytes(path);
        try { store.IssueRuntimeBundle(request); }
        catch (ArgumentOutOfRangeException)
        {
            Check(Snapshot(store) == before, "undefined head issuance mutated the live store");
            if (bytes is not null)
                Check(File.ReadAllBytes(path!).SequenceEqual(bytes), "undefined head issuance changed committed bytes");
            return;
        }
        throw new InvalidOperationException("Undefined runtime head was issued.");
    }

    private static void CheckHidden(IHubArtifactStore store, string artifactId)
    {
        var artifact = store.GetArtifact(artifactId)!;
        Check(!RegistryReadAccess.IsPublic(artifact), "restricted artifact became public");
        var owner = new ClaimsPrincipal(new ClaimsIdentity([new Claim(ClaimTypes.NameIdentifier, Owner)], "synthetic"));
        Check(RegistryReadAccess.CanRead(artifact, owner), "retention owner lost access");
        Check(!store.Search(null, null, null, 1, 100, null, RegistryReadAccess.IsPublic).Any(x => x.Id == artifactId)
            && !store.SearchProjections(null, null, null, 1, 100, null, RegistryReadAccess.IsPublic).Any(x => x.Id == artifactId),
            "public search exposed restricted retained content");
        var controller = new HubRegistryController(store, new FileReleaseChannelManifestStore(new ConfigurationBuilder().Build()))
        {
            ControllerContext = new ControllerContext { HttpContext = new DefaultHttpContext() }
        };
        Check(controller.GetArtifact(artifactId).Result is NotFoundResult
            && controller.GetRuntimeBundleArtifact(artifactId).Result is NotFoundResult, "public read exposed restricted retained content");
        var projection = store.GetRuntimeBundleArtifact(artifactId)!;
        bool isCurrent = store.GetRuntimeBundleHead(projection.SessionId, projection.SceneId, projection.Head)?.CurrentArtifactId == artifactId;
        if (isCurrent)
        {
            Check(controller.GetRuntimeBundleHead(projection.SessionId, projection.SceneId, projection.Head).Result is NotFoundResult,
                "public head lookup exposed a restricted artifact");
            var listed = (RuntimeBundleHeadListResponse)((OkObjectResult)controller.GetRuntimeBundleHeads(projection.SessionId, projection.SceneId).Result!).Value!;
            Check(listed.Heads.All(x => x.CurrentArtifactId != artifactId), "public head list exposed a restricted artifact");
        }
        controller.HttpContext.User = owner;
        Check(controller.GetArtifact(artifactId).Result is OkObjectResult
            && controller.GetRuntimeBundleArtifact(artifactId).Result is OkObjectResult, "owner read lost retained content");
        if (isCurrent)
        {
            Check(controller.GetRuntimeBundleHead(projection.SessionId, projection.SceneId, projection.Head).Result is OkObjectResult,
                "owner head lookup lost retained content");
            var listed = (RuntimeBundleHeadListResponse)((OkObjectResult)controller.GetRuntimeBundleHeads(projection.SessionId, projection.SceneId).Result!).Value!;
            Check(listed.Heads.Any(x => x.CurrentArtifactId == artifactId), "owner head list lost retained content");
        }
    }

    private static HubArtifactStoreBackupPackage Legacy(HubArtifactStoreBackupPackage backup) => backup with
    {
        ContractFamily = "hub_state_backup_v1",
        RuntimeBundleArtifacts = backup.RuntimeBundleArtifacts.Select(x => x with { BundleFamilyId = $"runtime-family:{x.SessionId}:{x.SceneId}" }).ToArray(),
        RuntimeBundleHeads = backup.RuntimeBundleHeads.Select(x => x with { BundleFamilyId = $"runtime-family:{x.SessionId}:{x.SceneId}" }).ToArray()
    };

    private static HubArtifactStoreBackupPackage JsonRoundTrip(HubArtifactStoreBackupPackage backup) =>
        JsonSerializer.Deserialize<HubArtifactStoreBackupPackage>(JsonSerializer.Serialize(backup))!;

    private static HubArtifactStore RoundTrip(IHubArtifactStore store)
    {
        var restored = new HubArtifactStore();
        restored.RestoreBackup(JsonRoundTrip(store.ExportBackup()));
        return restored;
    }

    private static string Snapshot(IHubArtifactStore store) =>
        JsonSerializer.Serialize(store.ExportBackup() with { ExportedAtUtc = DateTimeOffset.UnixEpoch });

    private static void RejectRestore(IHubArtifactStore store, HubArtifactStoreBackupPackage backup, string scenario, string? path = null)
    {
        string before = Snapshot(store);
        byte[]? bytes = path is null ? null : File.ReadAllBytes(path);
        try { store.RestoreBackup(JsonRoundTrip(backup)); }
        catch (InvalidDataException)
        {
            Check(Snapshot(store) == before, "rejected restore mutated the live store: " + scenario);
            if (bytes is not null)
                Check(File.ReadAllBytes(path!).SequenceEqual(bytes), "rejected restore changed disk bytes: " + scenario);
            return;
        }
        throw new InvalidOperationException("Ambiguous restore was accepted: " + scenario);
    }

    private static void Check(bool condition, string message)
    {
        if (!condition) throw new InvalidOperationException(message);
        _checks++;
    }
}
