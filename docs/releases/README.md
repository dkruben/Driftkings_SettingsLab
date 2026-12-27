# Release validation and promotion

This is the human guide for the release gates. The full technical reference is [docs/AI_CONTEXT.md](../AI_CONTEXT.md), section 7. Commands run from the repository root.

## Principles

- The compiler target identifies the source client. In new build reports, `runtime_realms` describes distribution policy and `evidence_realms` describes reviewed inputs. Only the validation record states which clients were tested. Never turn a distribution entry into a regional result.
- The 0.1.11 installer is immutable and EU-only. Keep its original regional decisions. The [0.1.12 international release](0.1.12-validation.md) has its own regional decisions and protected approval. Each subsequent release requires independent review. The existing schema 2 updater has no regional routing. Resolve known native incompatibilities before offering a shared update.

- **A stable is built from its own committed version.** Promotion never renames a beta. The stable is compiled again, has its own artifact names and manifest, and receives a new signature.
- **A beta is optional.** A stable can be published directly. A beta-backed stable is used when a beta was published and tested. The two routes are distinct artifacts when their versions differ.
- **Compilation, signing and publication are local steps.** The build needs the game client, and the signing key stays offline. Only the read-only gate runs on GitHub.
- **Approvals bind complete digests.** The approval names the complete SHA-256 of the inventory (`SHA256SUMS.txt`) and of the validation record. Abbreviated digests are for display only.
- **Each regional result is evidence for that region only.** A region is never claimed compatible by another region's result, nor by matching version numbers.
- **Traceability goes in `promotion.json`.** The updater rejects unknown fields, so `release.json` carries no extra keys.

## Validation records

A validation record is a plain-text file with fixed rules. It records what a person checked on a candidate, using `PASS`, `FAIL`, `NOT TESTED` or `NOT APPLICABLE`. The tools never fill in results.

- Beta records live at `docs/releases/<beta-version>-validation.md`. Create one with `python build_tools/validation_record.py new <beta> --commit <sha> --package-sha256 <sha>` and check it with `validation_record.py check <beta>`. The [template](validation-template.md) shows the structure.
- Direct stable records are supplied to the gate as a file (`--record`) and bind to the stable version, the artifact commit and the package digest.
- Any production realm (EU, NA, ASIA or CN) can be marked `OUT OF SCOPE` by one release record, with owner approval, for that release only. Every region must still be accounted for, and an out-of-scope region is never claimed as verified. No realm has permanent priority.

The evaluation refuses a record when the decision is not `APPROVED`, the approver or date is missing, the commit or version does not match, a blocking check is not passed, a `BLOCKER` issue is open, or an automatic check has no evidence.

## Stable release walkthrough

`python -B build_tools/release.py status <X.Y.Z>` (read-only) always names the next step. **Auto** means the tool does it without authorization. **Owner** means a person decides or acts.

| # | Who | Where | Command or action |
| --- | --- | --- | --- |
| 1 | Owner | `develop` | `release.py prepare <X.Y.Z>` sets `release.json` and `VERSION` (Auto). Review the changelog, commit, push, open a pull request from `develop` to `main` and merge it once `validate` passes. That merge commit is the **artifact commit**. |
| 2 | Auto | build host, clean checkout of the artifact commit on `main` | `release.py build <X.Y.Z> --target <target>`: compiles, attaches the Setup and the WGMods ZIP, runs the artifact suite and writes unsigned evidence. It needs no signing material. A valid build of the same commit and target is reused. |
| 3 | Auto + Owner | build host, then the signing machine | `release.py sign <X.Y.Z>` copies the candidate to `signing_root` (Auto). On the signing machine, run `sign_candidate.py sign --candidate <signing_root>/stable/<X.Y.Z>`. The owner types the printed phrase; only then is the key read. When the build host is also the signing machine, `release.py sign <X.Y.Z> --confirm "<phrase>"` does this step. Back on the build host, run `release.py sign <X.Y.Z>` (or `resume`) to finalize and promote into `build/releases/stable/<X.Y.Z>` (Auto). An existing signed candidate is never signed again. |
| 4 | Auto | build host | `release.py verify <X.Y.Z>` checks both signatures, the artifacts and the manifest. |
| 5 | Auto | build host | `release.py validate <X.Y.Z> --run-suites --k2` drafts `build/validation/<X.Y.Z>/validation-record.md`. The draft includes CI and signature evidence, suite results bound to the commit, regional evidence, the isolated K2 run and the change impact. Valid evidence is reused. It never approves. |
| 6 | Owner | `develop` | Complete the record: regional decisions, rows you tested, K2 state, `APPROVED`. Save it as `docs/releases/<X.Y.Z>-validation.md` and merge it to `main` (documentation only; the artifact commit is unchanged). |
| 7 | Auto + Owner | build host | `release.py publish <X.Y.Z>` prints the single owner review and, when the record is complete, dispatches `promotion-gate.yml` once (Auto). It never publishes. |
| 8 | Owner | GitHub | Approve the waiting `stable-release` deployment of that run. The approval is valid for 7 days. |
| 9 | Auto | build host | `release.py publish <X.Y.Z> --approved` checks the approval and creates or reuses the draft. It checks the approval again, publishes, and verifies the published assets and tag. |
| 10 | Owner | WGMods | Submit `Driftkings-<X.Y.Z>-WoT-<game>-Setup.zip` (the WGMods archive holds only the Setup) from the promoted folder, with the description, installation and moderator notes kept beside the release evidence (for 0.1.9: `..\Release_Evidence\Driftkings-0.1.9\`). |

**Recovery.** `release.py resume <X.Y.Z>` re-observes, runs the next local step and reconciles drafts. It never publishes or dispatches. After an interruption during publication, `resume <X.Y.Z> --approved` continues on the same draft. Several drafts, a draft for another commit, or changed artifacts stop with the reason; nothing is deleted. A published release is never recreated or overwritten.

**Equivalent underlying commands** (supported, same rules): `promote_release.py prepare / build --unsigned / finalize / check / publish --stable X.Y.Z --record <file> --target T [--confirm <token>]` and `sign_candidate.py prepare / sign / finalize`. `publish --confirm` needs the same fresh protected approval. The authorization rules are in [AI_CONTEXT.md](../AI_CONTEXT.md), section 7. The combined `promote_release.py build` without `--unsigned` needs the private key on the build host and is not used for stables.

**Change impact.** `validate` and the gate classify the changes since the newest published stable release. Documentation or version-only changes need no release. Release-manager, validation, K2 and test changes leave the runtime unaffected. Signing, publication, installer and updater changes need their rows and negative tests. Unknown paths get the full policy, and K2 is always required. Categories and the one relaxation: AI_CONTEXT section 7.

## Beta (prerelease) workflow

1. Owner: `release.py prepare <X.Y.Z-beta.N>`, commit and push.
2. Auto and Owner: `release.py build`, `sign` and `verify`, exactly as for a stable. The candidate is promoted into `build/releases/beta/<version>`.
3. Owner: complete `docs/releases/<beta>-validation.md` (`release.py validate` drafts it).
4. Owner: publish with `publish_release.py`. `release.py status` prints the exact command: `python -B build_tools/publish_release.py build/releases/beta/<version> --approval <approved record> --publish --live`. Run it from a clean checkout of the built commit, passing a copy of the approved record kept outside the tracked tree. It needs green CI and an unused tag, and it refuses stable releases. `--prerelease-k2-pending` accepts an open K2 row only with the documented owner exception.

The release manager does not publish betas: `promote_release.py --beta` is the beta-to-stable route below.

## Beta-to-stable (legacy route)

To publish a stable from an approved, published beta: `promote_release.py prepare / build / check / publish --beta <beta>`. The stable commit may differ from the beta only in permitted metadata, and the gate uses route `beta`. The direct stable walkthrough above is the normal route.

## Local signing configuration

Create `build_data/signing.local.json` on the signing machine only. It is git-ignored. It holds two paths: `signing_root` (the directory the candidates are copied to, for example `D:\Offline\sign`) and `signing_key` (the owner's private-key file, located by the owner). Environment variables `DK_SIGNING_ROOT` and `DK_SIGNING_KEY` override them. No key path or filename belongs in a tracked file. The build host needs only `signing_root`.

Exit codes of `sign_candidate.py`: 0 success, 2 refused (the message says what is wrong or safe to retry), 3 cancelled by the owner.

## Frozen candidates

A candidate is **STAGING** while it can still change, for example while an installer is attached. It becomes **FROZEN** once it is stamped or signed. A frozen candidate is never edited, rebuilt or repackaged. Publication only verifies and uploads its bytes.

## Release tools

| Tool | Role |
| --- | --- |
| `release.py` | Primary operator entry point (stable and beta build, signing, validation, stable publication). |
| `sign_candidate.py sign` | Primary entry point on the signing machine. |
| `publish_release.py` | Beta publication entry point; internal dependency for packaging checks, CI evidence and release creation. Refuses stables. |
| `promote_release.py` | Required internal dependency (stable authorization, finalization, publication); supported legacy entry point, including the beta-to-stable route. |
| `sign_release.py` | Required internal dependency; supported manual signing entry point. |
| `validation_record.py` | Required internal dependency; supported `new` and `check` commands. |
| `k2_validation.py`, `k2_schedule_worker.py`, `release_state.py`, `publication_state.py`, `run_retention.py` | Internal dependencies. Run retention through `compiler.py --retain-runs`. |
| `update_release.py` | Retirement candidate: it rebuilds an existing release with the key on the host. It never replaces a published stable's assets. |

## Historical releases

Releases published before this process (for example 0.1.7, built through `0.1.7-beta.2`) keep their original records and checksums. They remain valid under their own contract.
