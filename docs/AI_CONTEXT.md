# Driftkings SettingsLab architecture and release reference

This document covers the runtime, build inputs, validation and release process. The filename is retained for existing links and build evidence. Dated observations describe the specified builds only.

## 1. Project identity

- **Purpose:** an interface modpack for World of Tanks: battle, hangar and aiming enhancements, vehicle markers and one settings panel.
- **Repository:** `https://github.com/dkruben/Driftkings_SettingsLab` (GPL-3.0). Run commands at the root of the local checkout.
- **Technologies:** client runtime in Python 2.7; build tooling in Python 3; Flash/ActionScript 3 libraries; Gameface UI in ES5 JavaScript (tests with Node 20); installer in Inno Setup 6.7.1 with a small C# helper.
- **Public release** [0.1.12 Stable](releases/0.1.12-validation.md) for WoT 2.4.2.2. One package supports compatible EU, NA, ASIA/SEA and CN clients. EU received an owner waiver. NA, ASIA and CN received source verification. K2 was accepted for the isolated signed upgrade only.
- **Historical release** [0.1.11 Stable](releases/0.1.11-validation.md) for WoT 2.4.2.2. Its Windows installer accepted EU only. The EU waiver and other regions' scope decisions belong to this version.
- **Historical release** [0.1.10 stable](releases/0.1.10-validation.md) for WoT 2.4.2.1.
- **Historical release** **0.1.9 stable** (`v0.1.9`, commit `14eade6e`) for World of Tanks **2.4.2.1**, published 2026-12-02 through the protected gate. Record `docs/releases/0.1.9-validation.md`: EU, ASIA and CN `SOURCE VERIFIED`; NA `OWNER WAIVER`; K2 `FIXED`. Earlier releases (0.1.7, 0.1.8) are historical.
- **Build inputs** The 0.1.12 build used EU SD 2.4.2.2 #1018. This target does not restrict distribution to EU. Version preparation, signing and publication are separate steps. See section 7.

## 2. Approved architecture

- One shared Wargaming codebase, with realm-independent compilation, installation, validation and publication.
- One primary compiler: `build_tools/compiler.py`.
- One independent installer: `build_tools/build_installer.py`, with Inno Setup scripts in `installer/setup/`.
- One unified run workspace: `build/runs/<run-id>/`.
- Two permanent branches: `main` and `develop`. Optional beta publication.
- Universal WOTMOD whenever compatibility is demonstrated.
- Exclusions: LESTA, RU and PT_RU are outside the project scope.

**All production regions have equal standing.** EU, NA, ASIA and CN are production regions. Common Test is a separate development environment. The selected input build may change without changing this policy.

Known contradictions in the implementation are listed in section 9.

## 3. Git strategy

- All development belongs on `develop`, including documentation, hotfixes, security patches, dependency changes, WoT updates, tests and release preparation. Use one permanent development checkout.
- Reserve `main` for authorised integration of stable releases and their official release documentation. Make no direct edits there. Separate release checkouts may be used for reproducible official builds.
- Validate locally, commit to develop, push to origin/develop and check CI. Prepare the version on develop and submit the release PR to main. After approval and merge, build the release, obtain the owner’s signature, complete final validation and publish through the protected gate.
- No evidence-only commits. Do not add commits that exist only to record a validation.
- Published tags and release artifacts are immutable. Never modify a published release.
- CI (`python-package.yml`, job `validate`, the context `protect-main` requires): every push to `main`, `develop` or `release/**` runs in its own concurrency group (its run id) and is never cancelled; pull requests into `develop` run too, and only a superseded pull request run is cancelled. Pull requests into `main` have no run of their own: their `validate` check is the push run of the head commit. No rule restricts the source branch; a head commit without such a push run has no check, so the merge stays blocked.

## 4. Entry points

All commands run from the repository root.

| Task | Command | Notes |
| --- | --- | --- |
| Development WOTMOD with matching #1011 inputs | `python -B build_tools/compiler.py --mode dev --target eu1011` | Add `--version X` for a package-only override. Writes only `build/runs/<run>/`. Development output is WOTMOD only. |
| Release staging candidate | `python -B build_tools/compiler.py --mode release --target <verified-target> --channel stable` | The tracked version must already match `build_data/release.json`. Output stays STAGING in the run. |
| Read-only plan | append `--plan` to any build command | Compiles nothing and writes nothing. |
| Installer | `python -B build_tools/build_installer.py --artifacts build/runs/<run>/output --compile --attach-to-release` | Adds the Setup and its WGMods ZIP to the staging output. Refused once the candidate is frozen. |
| Freeze and promote | `promote_release.py finalize --stable X.Y.Z --target T --folder build/runs/<run>/output` after the owner signs, or `python -B build_tools/compiler.py --promote-run build/runs/<run>` | Finalize verifies the signed candidate, writes the build stamp and promotes it once into `build/releases/`. The raw promotion refuses unsigned or unstamped candidates. |
| Retention | `python -B build_tools/compiler.py --retain-runs` (preview) and `--retain-runs --apply` | Never apply without reviewing the preview. |
| Unsigned stable build | `python -B build_tools/promote_release.py build --stable X.Y.Z --target T --unsigned` | No signing material. Compiles, attaches the installer, runs the artifact suite and writes unsigned evidence. Stops before signing. |
| Signing automation | `python -B build_tools/sign_candidate.py prepare --run <run>` (build host), `sign --candidate <dir>` (signing machine, with confirmation), `finalize --run <run>` (build host) | Wraps `sign_release.py` and the existing finalization. Finalization accepts a later checkout only through the artifact-commit rule (ancestor, and only tooling, docs or tests differ). The key path comes only from the local `build_data/signing.local.json` or `DK_SIGNING_KEY`. See `docs/releases/README.md`. |
| Offline signing (manual) | `python -B build_tools/sign_release.py <folder> --key <offline key file>` | The underlying signing step. The private key is never stored in the repository or on the build host. |
| Release manager | `python -B build_tools/release.py status / prepare / build / sign / verify / validate / publish / resume <version>` | `status` is read-only. `publish` shows the owner review and requests the protected approval once; it never publishes. `publish --approved` publishes a stable with the fresh protected approval. `resume` never publishes; `resume --approved` continues an authorized publication. A beta is built and signed here, and published with `publish_release.py`; `status` prints the command. See `docs/releases/README.md`. |
| Direct stable publication | `build_tools/promote_release.py prepare / build --unsigned / finalize / check / publish --stable X.Y.Z` | `build --unsigned` and `finalize` take no record. `check` and `publish` take `--record`. `publish --confirm <token>` needs the same fresh protected approval as `release.py publish --approved` (section 7). |
| Beta publication | `python -B build_tools/publish_release.py build/releases/beta/<version> --approval <record> --publish --live` | Supported beta (prerelease) entry point; refuses stables. `release.py status` prints the exact command. |
| Beta-to-stable (legacy) | `build_tools/promote_release.py build / check / publish --beta X.Y.Z-beta.N` | Stable from an approved, published beta. Same gates as direct. Not required for stable. |
| Artifact tests | `python -B tests/run_python.py --suite artifacts --wotmod <path-to-WOTMOD>` | Explicit path. |
| Build tests | `python -B tests/run_python.py --suite build` | About 810 tests. |
| Runtime tests | `python -B tests/run_python.py --suite runtime` | About 787 tests. |

**Compatibility aliases still accepted:** `--mode debug` (same as `dev`, WOTMOD only), `debug.cmd` and `release.cmd` (wrappers around `build_tools/run_build.cmd`), `--isolated-output` (accepted; every build already uses the run layout).

**Retired:** the `beta_version` gate input (use `route` and `version`), the `build/experiments` layout and the release-time installer directories.

## 5. Dependencies and toolchain

### Distribution and regional evidence

The supported production list is `game.supported_realms` in `build_data/build_config.json`. Its vocabulary must agree with the production validation record. A target identifies one reviewed source build. New reports list `runtime_realms` for distribution and `evidence_realms` for reviewed inputs. Neither field records a gameplay result. The compiler embeds the distribution policy in the Python package and the update helper. Dev/debug and CT builds receive no production update permission.

For a new patch, keep each generator tied to its source identity and reviewed pins. Compare each available region's native resources independently. Document missing inputs as unverified. For a known incompatible required resource, record the affected region and generator under the production profile's `incompatible_resources` mapping. A non-empty mapping blocks shared distribution until the conflict is resolved. Schema 2 supports one shared package per game version. It cannot safely route a variant to only one region. Optional service failures should be handled by the component concerned.

### Multi-build target selection (Phases 5A to 5C)

The schema remains at version 1. `target_spec` in `build_tools/validate_build_data.py` resolves the effective identity. Legacy production entries with only `realm` and `build` retain the global game version, the matching `production_clients[realm]` pin and the reviewed realm profile. Existing cross-realm aliases retain their own reference checks. CT uses its own build and version table.

| Target | WoT | Build | Revision | WGC snapshot | Resource selection |
|---|---|---|---|---|---|
| eu1011 | 2.4.2.1 | 1011 | 2672068 | 2.4.2.5544 | Historical production profile EU |
| eu1018 | 2.4.2.2 | 1018 | 2683203 | 2.4.2.5556 | Independent EU input profile for shared distribution. See the release-specific evidence. |

To add a production build alongside an existing one, declare `realm`, `build`, `game_version`, `revision`, `snapshot` and the explicit boolean `development_only` on its target. The optional `overrides` revision is checked against the XML when pinned. Use a separate `reference.production_profiles[<target>]` after review. Target-specific profiles cannot alias another build. Their pinned identity must match the target. Selection by realm alone fails when ambiguous. Explicit selection must agree with the installed client and the reference. The controller resolves a fresh set of generators for each build.

For EU #1018 set `targets.eu1018.game_root` and `targets.eu1018.reference_root` in the ignored local toolchain. The latter must contain `.version_name` and `sources/version.xml`. The reference commit is `9937a1e2d53e96c2af45ecc2eb4c7ba0f19b1f86`. The observed EU client is SD with overrides revision 2683553.

```text
python -B build_tools/compiler.py --mode dev --target eu1018 --plan
```

With the [EU inputs](releases/2.4.2.2-eu1018-inputs.md) available, the development plan checks all 17 generator selections, 13 Gameface transformations, the four reviewed dependency chunks, the native movie, the Flash libraries and required tools. Expect `buildable: true`, no blockers and exit code 0 for the verified EU SD installation. A partial profile is diagnostic-only. Never substitute another build's resources. The eu1018 profile permits production planning. Its dev and debug packages still carry the compiled development restriction. Only release mode may use its production updater. The successful plan gives no runtime or publication approval.

For a separately authorized development build use `python -B build_tools/compiler.py --mode dev --target eu1018`. Two byte-identical development builds preceded a limited special-mode session. Use `python -B build_tools/compiler.py --mode release --target eu1018 --plan` for read-only production checks. The official unsigned build requires the merged artifact commit. For isolated tests use `node tests/frontend/lobby/test_eu1018_gameface.js` and the Python suite in `tests/build/test_eu1018_inputs.py`. The optional `DK_EU1018_BATTLEINFO_FIXTURE` selects an isolated, unmodified BattleInfo input for `node tests/frontend/lobby/test_native_results.js`. For EU-only testing set `DK_CT_SOURCES` to an empty fixture directory. Never commit game bundles.

For the matching EU SD client use `python -B build_tools/acquire_flash_inputs.py --realm EU --build 1018 --client <client-root> --install-tree`. Verify with `python -B build_tools/acquire_flash_inputs.py --realm EU --build 1018 --check-cache`. Keep proprietary libraries ignored. Each independent profile pins the raw SHA-256 of every selected manifest. Update pins only after reviewing the corresponding inputs and outputs. List missing Gameface contracts explicitly in `pending_gameface`. Do not point them at historical files. The catalog version list in `build_data/locales.json` permits explicit reuse after validation.

The WoT version determines the distribution directory, release metadata and evidence. The package version in WOTMOD `meta.xml` stays the DSL version. For a target-specific blank validation record use `validation_record.py new <DSL-version> --target <target> --commit <commit> --package-sha256 <digest>`. Omitting the target retains the legacy production version. Release eligibility still requires separate verified evidence and the existing approval process.

### Local inputs

- **Source references:** the [regional source repository](https://github.com/izeberg/wot-src) provides 2.4.2.2 snapshots for EU #1018 (2.4.2.5556), NA #1020 (2.4.2.5557), ASIA #1017 (2.4.2.5554) and CN #1019 (2.4.2.5555). The eu1018 profile supplies the reviewed build inputs. For these four builds, 13 Gameface resources, four JavaScript chunks and eight native Flash movies were compared by raw SHA-256 and matched across regions. The full GUI packages differ. Recheck the selected files for any new build. This comparison does not extend the compiler input profile or establish runtime validation. Preserve older snapshots separately. Common Test has its own development inputs.
- **Local toolchain:** `build_data/toolchain.local.json` (git-ignored). Path precedence: CLI argument, then `DK_*` environment variable, then the `targets` section for the selected target, then the local default, then discovery.
- **Required tools:** Python 2.7 (for the compile worker), Flex SDK (`mxmlc`), Java 8, the Adobe Animate `playerglobal.swc`, a C# compiler (Roslyn preferred), Inno Setup 6.7.1 and Node 20.
- **Reference handling:** only eight reviewed Python reference files may be compared after CRLF-to-LF normalization. Bare CR is refused, and every other byte is compared exactly. Binary resources, SWF, SWC, WOTMOD, patch files and signed manifests are compared by raw SHA-256.
- **EU #1011 Flash inputs:** populate the ignored local SWCs from the matching client with `python -B build_tools/acquire_flash_inputs.py --realm EU --build 1011 --client <client-root> --install-tree`. The manifest and the embedded SWF digests pin the acquired libraries.
- Keep drive letters, game locations and tool paths in local configuration.
- **Never put private keys, credentials, tokens or secrets in the repository or in any document.**

## 6. Build architecture

```
build/
  runs/<run-id>/            run-owned workspace (the only place for new build output)
    workspace/              intermediates, worker jobs, installer input and Setup output
    output/                 WOTMOD, distribution, manifests, checksums
    evidence/               build report, state, logs, installer evidence
  releases/<channel>/<ver>/ canonical frozen candidates (promotion target)
  cache/                    genuinely needed caches (for example Flash inputs)
```

Other folders under `build/` are historical: `backups/`, `candidates/`, `diagnostics/`, `reference/` and older runs. Do not delete them without owner approval.

**Run workspace:** each run has its own folder. Its workspace is not shared with other runs. Its evidence is kept with its output.

**Development output:** WOTMOD and evidence only. No distribution, no installer, no release metadata.

**Release output:** the distribution ZIP, the manifest and modpack metadata, `SHA256SUMS.txt`, the Setup and its WGMods ZIP when attached, and the build report.

**Installer workspace:** `workspace/installer/input`, `workspace/installer/output`, and `evidence/installer/` with the Inno Setup log and verification record.

**Atomic promotion:** a run is copied once into `build/releases/`, staged first and then moved into place. A release that already exists is refused unless it is byte-identical.

**Frozen candidate protection:** a candidate is STAGING while it has no stamp and no signature, and it may change while staging. It is FROZEN once `.promotion-build.json` or `release.json.sig` exists. A frozen candidate is never changed, and only promotion copies it.

**Retention:** successful development runs keep their WOTMOD and evidence for the three newest per target; their workspace is removed. Failed runs keep evidence for 14 days. Release runs, runs marked `evidence/RETAIN`, unknown or historical layouts, active runs and referenced runs are protected. Preview first.

**Removed in the Phase 6.3 cleanup (verified SHA-256 duplicates or regenerable):** `build/unified/`, `build/staging/`, `build/gameface/`, `build/flash/`, `build/native/`, `build/installer_input/` and the `build/debug/beta/0.1.8-beta.1` mirror. The `package.output`, `package.debug_root` and `python.staging_root` configuration keys were removed.

**Retired global writes (do not reintroduce):** `build/debug/`, `build/unified/`, `build/staging/`, `build/flash/`, `build/gameface/`, `build/native/` (as copies), `build/previous/`, `build/experiments/`, `build/installer/`, `build/installer_input/`.

**Logical identifiers that look like paths:** generator outputs such as `build/flash/...` in `build_config.json` and the `components.json` sources are catalog identifiers. The files themselves live in the run workspace. Do not remove them because they resemble old paths.

## 7. Release lifecycle

1. Prepare and commit the intended version (`release.json` and the runtime version file).
2. Compile the unsigned staging candidate in `build/runs/<run>/output`.
3. Generate and verify the WOTMOD and distribution.
4. Attach the Setup and generate the WGMods Setup ZIP.
5. Verify the complete distribution and finalize the checksum list.
6. Sign: `release.json.sig` covers the manifest, and `SHA256SUMS.txt.sig` covers the complete inventory. Both use the project's own signature module, with the offline key.
7. Stamp the verified candidate (this is the last write, and it is outside the inventory).
8. Record verification and approval evidence.
9. Atomically promote the frozen candidate into `build/releases/`.
10. Publish exactly those bytes through the protected `stable-release` environment.
11. Verify the remote asset digests.

**Signatures are not Authenticode.** The Setup executable is not Authenticode-signed, and no commercial code-signing is used.

**Manifest schema:** the runtime manifest rejects unknown fields. `release.json` must not gain new keys. The Setup ZIP is covered by `SHA256SUMS.txt`, which is covered by the detached inventory signature.

**Embedded defaults archive:** `Driftkings-defaults.zip` is required inside the distribution. The shipped updater reads it there. The standalone public defaults asset is kept for the published 0.1.7 only; new candidates do not publish it.

**Approval bindings:** approvals bind the complete SHA-256 of the inventory and of the validation record. Abbreviated digests are display and lookup values only. Historical abbreviated titles (`0.1.7-beta.2`) are accepted for historical verification only.

**Protected environment:** the approval environment `stable-release` must keep its required reviewers. Direct stable publication has no waiver.

**Stable publication authorization (one policy, `promote_release.stable_authorization`).** Both `release.py publish --approved` and `promote_release.py publish --stable … --confirm <token>` publish a stable only with all of the following:

- a `promotion-gate.yml` run of this repository, on `main`, from `workflow_dispatch`, whose run-name binds the direct route, the version, the artifact commit, the full `SHA256SUMS.txt` digest and the full record digest;
- both gate jobs ("Validate promotion" and "Environment approval") succeeded exactly once;
- the approval came from a required reviewer of `stable-release`;
- the approval is under 7 days old.

The age is measured from the start of the approval job. This is a documented proxy: the approvals API has no time, and GitHub starts that job only after the approval. The approval is read again immediately before the draft becomes public. Unreadable or ambiguous evidence refuses. The legacy token selects the bytes and never replaces the approval. A preview needs no approval and publishes nothing. An existing matching draft is reused, and a published release is never overwritten. A beta (prerelease) is published by `publish_release.py --approval <record> --publish`, which refuses stables. `promote_release.py --beta` is the legacy beta-to-stable route with its own gate (`find_gate`). `update_release.py` never replaces the assets of a published stable.

**Change impact (`validation_record.change_impact`).** It compares the newest stable tag below the candidate that is a published, non-prerelease GitHub release with the candidate commit. A local or unpublished tag is never the base. Renames count both paths, deletions count, and unmatched paths are `unknown`.

| Change | Category | Consequence |
| --- | --- | --- |
| Release manager, validation, K2 executor, tests | `release-tooling` | Runtime unaffected. These modules are never imported by a product builder; a test checks the import closure. |
| CI and gate workflows | `release-security` | Runtime unaffected; negative tests required. |
| Signing and publication tools, the updater signature module | `signing` | Product; targets updater rows; negative tests required. |
| Installer, `licence`, updater | `updater` | Product; targets install, updater, uninstall and startup rows; negative tests required. |
| Gameface; Flash/UI | `gameface`; `ui` | Product; targets their rows. |
| Runtime, build tooling, native inputs, unknown paths | as named | Product; target every row. Native and unknown changes need current evidence for EU, NA, ASIA and CN. |
| Docs; version-only edits | `docs`; `version` | No release required. |

K2 is mandatory for every stable. The impact only adds notes; results stay `NOT TESTED`.

The single evaluator relaxation: a production record needs no runtime-verified realm when all of the following hold:

- the gate recomputed the impact, bound to the record's commit;
- the impact shows only runtime-unaffected categories;
- all four realms are `SOURCE VERIFIED` with the candidate digest.

Everything else still applies, and an unknown impact relaxes nothing.

**Direct stable and beta:** stable does not need a published beta. Beta publication is optional. A beta and a stable with different versions are distinct artifacts, and a signed beta is never renamed into a stable.

**Never rebuild or repackage a frozen candidate during publication.** Publication only verifies and uploads exact bytes.

## 8. Validation knowledge

Status values include **PASS**, **PARTIAL**, **NOT TESTED** and **NOT APPLICABLE**. The following dated results and the component history in section 10 apply only to their original candidates. See section 1 for the public release.

| Item | Status | Scope and commit | Limitation |
| --- | --- | --- | --- |
| Build suite | PASS | Protected CI on `bff12143` (main and develop push runs) | Historical skips need unavailable references. |
| Release manager lifecycle (simulated) | PASS | Synthetic keys and mocked GitHub: build, signing, finalization, validation and K2 evidence, owner review, approval request, approved publication, interruption and recovery (`tests/build/test_release_pipeline.py` and others) | The release-manager `--approved` route, its gate dispatch and a real K2 run await their first production use. |
| v0.1.9 integrity (read-only) | PASS | 2026-12-02: `release.py status` and `verify`; all 11 public assets equal the local signed folder; tag `14eade6e` unchanged | Not rebuilt, re-signed or republished. |
| Runtime suite | PASS | Current tree (787 tests) | Source tests; not a client run. |
| Client identities | PASS | NA #999 (2664941) and EU #1000 (2664941) | CT #996 was recorded separately. |
| NA and EU consumed-resource equivalence | PASS | Source comparison of 13 Gameface resources, 8 SWCs and 1 vehicle-marker SWF | Equivalence of sources is not runtime validation. |
| Reviewed Python reference equivalence | PASS | Eight reviewed files, LF and CRLF only | Other files must match raw bytes. |
| Real NA development WOTMOD | PASS | `0.1.8-beta.2`, SHA-256 `68220ffa…cbca4` | Built before the installer fix. |
| Real release staging distribution | PASS | `0.1.8-rc.1`, WOTMOD `07b5a545…8f33a`, dirty source (temporary version edit) | Unsigned, unpublished, test-only. |
| Real Inno Setup compile | PASS | Inno Setup 6.7.1, Setup `488817ac…1dca96c`, WGMods ZIP `0d94fcbb…09dbb` | The compile ran before the destination correction. |
| WGMods ZIP verification | PASS | One executable, exact SHA-256 match | Only the test candidate. |
| Published 0.1.7 updater compatibility | PASS | Shipped updater modules run under Python 2.7 on the published 0.1.7 and the new distribution | Rollback not exercised. |
| NA runtime (owner checklist) | PASS | `0.1.8-rc.1` on NA #999; game log shows startup, hangar, battle, replay and shutdown; no SettingsLab exception | Native launcher and settings open/close are confirmed by the owner, not by log lines. |
| Installer destination safety | PASS (source tests) | `fix(installer)` commit `ead3fbbb`: 21 static tests | The Pascal code is **not compiled**. |
| Corrected installer executable | NOT TESTED | — | Needs an authorised compile and an isolated run. |
| Isolated install and uninstall | NOT TESTED | — | Only in an isolated Windows environment. |
| Full updater run and rollback | NOT TESTED | — | Needs an isolated client copy. |
| Real GitHub promotion gate | PASS | v0.1.9 direct route, approved by the `stable-release` reviewer, published through `promote_release.py publish` | Before the Phase 4 freshness policy; the next stable is its first use. |
| Historical 0.1.7 artifacts | PARTIAL | Two artifact-suite checks skip (missing historical references) | Restore references to run them. |

**Live client state (incident):** on 26 November 2026 the Setup installed the `0.1.8-rc.1` test WOTMOD into the live NA client (`mods\2.4.2.0\driftkings.wotmod`), appended `mods\configs\driftkings\installer\unins001.*`, and created a current-user uninstall entry. The owner has **not** authorised restoration or cleanup. Do not change this state without explicit owner authorisation.

**Validation policy:** rerun a check only after a relevant code change, changed inputs, changed client resources, a changed contract, a regression, a specific technical reason, or an owner request. Prefer focused tests for a single component. Historical validation is evidence, not a guarantee.

## 9. Realm-independence notes

These are recorded so that future work does not treat them as intended design:

- The historical 2.4.2.1 profiles for NA, ASIA and CN alias the reviewed EU profile with region-specific overrides. The 2.4.2.2 `eu1018` target has its own independent input profile. Never reuse historical aliases as proof for a new build.
- Scope is candidate-specific: any production realm (EU, NA, ASIA, CN) may be marked OUT OF SCOPE by one release record, with owner approval, for that release only. Every region must still be accounted for, and an out-of-scope region is never verified compatibility. No realm has permanent priority.
- `validate_build_data.py` and `vehicle_markers_patch.py` keep a `995` fallback for the historical native lock that has no `clientBuild` field. This is a legacy contract, kept on purpose.

## 10. Pending work and component status

### Statistics modernization Phase 1

**Acquisition.** WN8, XTE, XTDB and rating scales retain hangar-only dispatch and application, one worker at a time, a 24-hour success interval, and 30-minute failure backoff. HTTP Retry-After can defer the next attempt further. All five expected-value feeds use an isolated certificate- and hostname-verified HTTPS opener with system trust and same-origin HTTPS redirects. The 10-second socket inactivity timeout and 30-second budget checked between blocking operations do not guarantee a hard total deadline. A blocked worker remains in flight until it returns. Phase 3D records the accepted native TLS and origin evidence and the remaining combined-candidate validation.

**WNX transition.** WNX is cache-only during Phase 1. The scheduler skips WNX even when its cache is missing or stale, and the HTML scraper has been removed. The official JSON adapter is exercised with synthetic fixtures. A distributed refresh requires publisher approval or a documented usage policy covering cadence and distribution. The package carries no publisher dataset. An existing valid `cache/stats/wnxexp.json` remains usable offline, including the legacy `source` and `data` layout. There is no source fallback and a missing cache yields unavailable WNX. A future enabled refresh can send WNX validators when a valid cache for the exact endpoint supplies them. A matching 304 counts as a successful check and leaves the file untouched. Publisher responses observed during the audit supplied neither ETag nor Last-Modified.

**Contract for independent implementations.** SettingsLab and SessionStats can use the same statistical fields and formula without a runtime dependency. Vehicle IDs are positive integers. Publisher damage, frags, spots and assistance are per-battle expectations, with positive damage/frags/spots and nonnegative assistance. Preserve publisher fallback rows and record their provenance. Distinguish missing inputs from measured zero. For the calculation SHA-256, sort rows by numeric ID and hash the ASCII decimal ID followed by a colon and four big-endian IEEE-754 binary64 values in damage, frags, spots, assistance order, canonicalizing signed zero to positive zero. Cache metadata records schema version, source, UTC retrieval time, publisher response timestamp, raw response SHA-256, calculation SHA-256, formula identity, assistance policy and verification status, fallback IDs, and validators when present. Publisher revision is optional and currently absent. The observed `meta.updated` changes without a dataset change. Only the canonical calculation data and local formula and policy identities determine the active calculation revision.

**Formula and coverage.** `tomato-wnx-750-200-50-v1` uses assistance at 0.67 on both sides, the publisher's ratio clamps, weights 750/200/50 and exponent 0.45. Single-tank calculation rounds before applying 1.65 and preserves the fractional result. Overall calculation rounds after applying 1.65 and sums battle-weighted expectations and actual totals over the same included rows. Integer display rounding is separate. The published overall example skips unlisted tanks. SettingsLab's generic aggregator uses matched valid rows, while its account wrapper deliberately requires full random-battle coverage. The same formula can serve SessionStats session scopes under their own stated eligibility rules.

**Assistance.** `radio-track-sum-v1` is the owner-authorized SettingsLab policy for local WNX. It uses radio and tracking assistance in account, carousel, hangar Marks, live battle and battle results calculations. The [pinned Unicum.gg implementation](https://github.com/unicum-gg/unicum.gg/blob/477615fe8aeb058caf94a9a3e25f91934fed922b/packages/shared/src/wot/ratings.ts) independently uses radio and tracking. Direct Tomato.gg clarification and dataset licensing remain pending. Existing expected-value caches remain usable with their original metadata. Client RandomStatsBlock subtracts pre-8.8 battles from `getBattlesCountVer2()`. Carousel and hangar Marks WNX now require that count to match the regular battle count. A synthetic dossier with 100 regular battles and 80 version-2 battles must show unavailable WNX, since the current source provides no matching post-8.8 damage, frags and spots totals for that calculation. The native assistance displays and the account coverage policy retain their behavior. The carousel reuses its other memoized values on WNX refresh. Surviving account rating snapshots recompute WNX lazily from their retained inputs, with no player API request.

**WNX colours.** Driftkings uses nine discrete bands in palette 3, with numeric limits from the pinned Unicum.gg reference and existing Tomato.gg named colours. The seven other continuous metrics keep their 100 breakpoints and the original shared HSL gradient. Their tables store thresholds and one shared hexadecimal sequence on disk. The loader reconstructs the original public bands. The authorities for the assistance policy and dataset licensing are unchanged.

### Statistics modernization development closeout (Phase 3D, 2026-12-02)

**Frozen internal candidate.** The owner accepted `0.1.9-rc.1` on EU `2.4.2.0 #1007` and NA `2.4.2.0 #1010` within the exercised hangar scope. Package ID `driftkings.unified`, filename `driftkings.wotmod`, size 14,031,784 bytes, SHA-256 `18ef77901a8ffcc3e93e662d55b1781cd088df8df1a545ccf790091431850d21`. Build artifact `../Release_Evidence/archive/runs/20261202T000320Z-1ad8abe2/output/driftkings.wotmod` (archived; index in that folder). Source baseline `a5732344` plus accepted Phase 1 working-tree changes and production statistics logging. The candidate version is package-only. Tracked release metadata remains `0.1.8`.

**Accepted automation.** Python 3 runtime and build 1,575 passed, 2 skipped. Windows Python 2.7 runtime 947 passed. Node frontend 32 passed. Packaged artifact tests 7 passed, 2 skipped. Total 2,561 passed, 4 skipped. Source skips were the installed-client test pinned to historical NA #999, whose skip message requests `DRIFTKINGS_NA_CLIENT`, and the descriptor test requiring a real POSIX `/proc/self/fd`. Artifact skips were the unavailable historical `0.1.8-beta.2` reference requested by `DK_TEST_REFERENCE_WOTMOD` and `build/reference/fase3c-*.wotmod`. Rerun accepted suites only after a relevant change or owner request.

**Accepted native scope.** EU and NA passed verified certificate-chain and hostname checks, trusted-root loading, trusted HTTPS, and rejection of expired, wrong-host, self-signed and untrusted-root certificate controls under embedded Python 2.7.18. EU separately retrieved and validated all four XVM feeds and passed in-memory normalization (WN8 1,000 entries, XTE 911, XTDB 911, rating scales 5, all HTTP 200 with zero redirects). The diagnostic and candidate transport fingerprint is `ea1ac0add9730b4ce141da956bc057f6ab03022529d000eba37d56d8d33fd728`. The combined candidate passed startup, native hangar registration, and legacy WNX loading on both realms. Each applied 1,008 WNX entries in cache-only mode. The owner accepted settings-panel and statistics screenshots and coexistence with SessionStats and DGI. Statistics caches were preserved and no new attributable regression was identified. Normal shutdown for the reviewed candidate sessions remains unverified. Negotiated TLS protocol was not recorded. Native redirect, size-limit and timeout cases remain fixture-only.

**Release acceptance criteria.** Keep the accepted candidate bytes and existing validation evidence. Before accepting production refresh on this candidate, review a naturally due run and record, for each of WN8, XTE, XTDB and rating scales, scheduler dispatch, verified opener use, successful retrieval and schema validation, safe publication, cache application and worker completion. No feed was due during the reviewed sessions. Retry remains pending until evidence shows backoff and last-known-valid-cache retention after a failure, either naturally or in a separately authorized isolated test. Preserve real caches and refresh timestamps. Standalone TLS and origin evidence covers those diagnostic scopes. Record normal shutdown only where supported by logs. Any public release remains subject to a separate owner decision and the existing release gates in section 7.

**WNX policy and preservation.** WNX remains cache-only. The frozen Phase 1 candidate used radio, tracking and stun assistance, with publisher equivalence unconfirmed. Publisher approval for automated acquisition and redistribution remains unresolved. The candidate excludes automatic Tomato.gg acquisition, the HTML scraper and bundled third-party expected values. Preserve the accepted NA Remove Fog recovery archive and session evidence.

**Rollback and evidence.** The historical Phase 3A archive contains integrity records, `rollback.json` and the accepted EU production-origin markers. Verified rollback files in that directory:

- EU `rollback-26aa6d7c07e1b2856a1c39f8bcf8d937a9c7246347114b7069b35283e79384c6.wotmod` (SHA-256 `26aa6d7c07e1b2856a1c39f8bcf8d937a9c7246347114b7069b35283e79384c6`).
- NA `rollback-8b80304138a38e24ef8ba703f950595f894922adfbd49d8ed6408b240e05a7e6.wotmod` (SHA-256 `8b80304138a38e24ef8ba703f950595f894922adfbd49d8ed6408b240e05a7e6`).

### Remove Fog

**Status:** functionally restored and accepted for the development candidate `0.1.8-beta.1`. The behaviour is the one reviewed in v0.1.6. Remove Fog is not part of the public 0.1.7 release and must not be advertised until a version that contains it is publicly released.

**Accepted development candidate:** version `0.1.8-beta.1`, target `ct996` (historical build evidence, not a production-realm requirement), mode `dev`, WOTMOD `build/runs/20261126T041020Z-e956d6e1/output/driftkings.wotmod`, SHA-256 `613447ace5747052559ddb7c74da48f23c344ffa163b0bd207de9970b1a8abd5`.

**Validation evidence (two kinds, kept separate):**

- *Owner-reported runtime validation (manual, in game):* the owner reports that all 12 manual points passed: fresh profile defaults OFF; no auxiliary package before explicit activation; manual activation works; package generation and installation after client exit work; the expected historical graphical effect is restored; the player preference persists; manual deactivation works; owned auxiliary package removal works; original fog behaviour is restored; reset restores OFF; the Portuguese settings descriptions were verified; and no related `game.log` errors were reported. These are the owner's observations; the repository holds no game logs or screenshots of them.
- *Automated test evidence (this repository):* runtime `core` group 222 pass; runtime `settings` group 113 pass; build contracts (fog contract, production readiness, own-window catalogue, installer destination and discovery, CT binaries) 55 pass. The helper binary carries the six historical leaf names, and its SHA-256 matches `helper.json`. These tests check structure and contracts; they do not measure in-game behaviour.

#### Owner correspondence (verbatim)

Original WGMods moderation feedback, supplied by the project owner:

> Please expand the listing and settings explanations to cover these behaviors clearly:
>
> * Fog removal is enabled in the supplied defaults and generates a separate Driftkings.RemoveFog.wotmod after the client exits. Explain how users disable it.
> * Clan reward collection also automatically unlocks progression stages using Tour of Duty coins and is enabled by default. Distinguish this from free reward collection and from credits/gold. Automatic Tour of Duty coin spending is accepted; please explain that behavior clearly.
> * Explain that the account manager stores protected credentials locally, that analytics is optional, and that the updater uses Windows helpers to install after client exit. Keep this information visible before users enable or use the corresponding features.
>
> The bundled executables were statically decompiled and inspected. No source-code upload is requested.

New explicit confirmation from Wargaming moderation, supplied by the project owner:

> Hello,
>
> Thank you for reaching out to confirm before implementing the change.
>
> Yes, restoring the optional Remove Fog feature with the exact same behavior reviewed in v0.1.6 remains acceptable under our current Fair Play policy, provided it remains disabled by default and requires explicit opt-in from the player.
>
> Please note that your upcoming update will still undergo our standard moderation review upon submission to ensure no unintended gameplay advantages have been introduced.
>
> Best regards

#### What the confirmation covers

- **Covered:** restoration of the exact historical behaviour reviewed in v0.1.6, provided the feature is disabled by default and requires explicit player opt-in.
- **Not covered:** expanded functionality, any new resource modification, and any exemption of the upcoming release from standard moderation review.
- **Mandatory conditions:** OFF by default; explicit player opt-in; no automatic activation on first installation, through installation profiles, or through ambiguous legacy configurations; previously recorded explicit player choices are preserved; reset to defaults restores OFF; disabling removes the owned auxiliary package after client exit; the restart requirement is shown to the player.
- **Standard moderation review still required** for the upcoming release submission.

#### Historical reference (verified in the repository)

- Tag `v0.1.6` (commit `cfa1ed4b`) contains the reviewed implementation. The published `driftkings.wotmod` (`bc392604…`) contains `core/fog_package.py` and `res/gui/driftkings/fog/Driftkings.FogPackage.exe` (`dd11d7c9…`). The published defaults set `removeFog` to `true`; that default was changed to OFF by `1e194db1`, which the confirmation requires.
- Exact transformation (`installer/source/fogpackage.cs`): boolean leaves `Fog/enable`, `VolumetricFog/enabled`, `VolumetricFog/enableGameplay` are replaced by an empty payload; density leaves `Fog/deferred/density`, `Fog/simplifiedDeferred/density`, `Fog/forward/density` are replaced by four zero bytes. These six leaves are the whole transformation. The same rewrite logic is in the `v0.1.6` helper and in the recovery reference `6ac1d7e7`. A test (`tests/build/test_optional_fog_contract.py`) asserts the lists.
- Local engine-side evidence (`WoT_Tools/wot-src-EU`, read-only): the leaves are data in `res/spaces/*/environments/*/environment.xml`. `VolumetricFog/enableGameplay` is `false` in 97 of 98 environment files and `true` in one. No client script reads these keys. The gameplay meaning of each leaf is therefore not established by local evidence; the moderation confirmation is what authorises the historical behaviour.

#### Implemented behaviour

- The Settings panel shows the Remove Fog control. It is OFF by default (`battle_preferences.json`, `default_values.py`).
- Turning it on writes an explicit choice to `mods/configs/driftkings/cache/fog/choice.json`. Legacy profile values never enable it; ambiguous states hold automatic action.
- The helper builds `Driftkings.RemoveFog.wotmod` locally from the game's map packages while the client runs, and installs it only after the client exits. A restart is requested only with the player's consent (`coordinated_restart`).
- Turning it off, or resetting to defaults, removes the owned package after client exit. A recovery copy is kept under `cache/fog/recovery/`.
- Ownership: the package is accepted only if its `meta.xml` id is `driftkings.removefog`. The helper records the installed path and SHA-256 in `cache/fog/owned.txt`.
- Uninstall (Inno Setup `CurUninstallStepChanged`, not compiled): removes only the recorded package, only inside `{app}\mods\`, only if the file name is `Driftkings.RemoveFog.wotmod` and its SHA-256 matches the record. Recovery copies and the cache folder are left in place.

#### Remaining limitations

- The Setup executable and the installer cleanup are not compiled or executed. The uninstall cleanup is covered by a static contract test only.
- Non-English moderation texts were written by the project and need native review.
- Standard WGMods moderation review is required before public distribution of any version containing Remove Fog. The official WGMods listing URL has not been supplied and must not be invented.

#### Phase 8 conclusions (functional regression inventory, owner decisions)

- **No additional unintended functional losses were identified** between v0.1.6, v0.1.7 and develop. The component registry (35 entries in `component_list.py`) and the settings definitions are unchanged apart from the Remove Fog restoration and the Tour Coin consent switch (default OFF).
- **Remove Fog has been recovered and validated.** The owner completed the manual runtime validation; see the Remove Fog section above.
- **Halloween TAB removal was intentional and owner-approved.** The Halloween TAB ally rating colours were removed because Halloween is a seasonal game mode. It is not restored, and its Fair Play status is not being investigated.
- **Seasonal features do not require permanent maintenance.** Seasonal game modes are addressed only when relevant to an active event and explicitly requested by the owner.
- **Architecture:** the native Gameface architecture is preserved. OpenWG and ModsListAPI are not restored. Battle cards are hosted in the owned window, and the settings open from the hangar footer launcher.
- **Documentation correction:** the README's "open Driftkings settings from the mods list" instruction was obsolete and now points to the hangar footer launcher.
- **Deferred to the upcoming visual correction phase:** battle card placement relative to the native HUD, and the appearance of the settings header image (`header_tank.jpeg`, removed in v0.1.7).
- **Phase 8 is complete.** No runtime code, compilation, automated test or push was performed in this phase.


#### Account Manager security review (Phase 9, complete, owner-accepted, 2026-11-26)

Method: code reading of `components/account_manager.py`, `core/accounts.py`, `gameface/lobby/account_manager.py`, `common/utils/filesystem.py`, the existing lobby tests, and the decompiled client's own use of `BigWorld.wg_cpdata` (`WoT_Tools/wot-src-EU`: `gui/login/Preferences.py`, `helpers/local_cache.py`). No real account file, password or credential was accessed; tests use synthetic values only.

**Verified storage behaviour**

- The file `accounts.manager` is `wg_cpdata(base64(zlib(JSON)))`. Each record's `email` and `password` are additionally passed through `wg_cpdata` individually (`core/accounts.py`, `save`). Writes therefore never produce a plaintext account file.
- Reading: `wg_ucpdata` is tried first. If it fails, the file is parsed as plain JSON, and only the exception type name is logged (debug level). If that also fails, `read_error` is set and every write is blocked, so the existing file is preserved.
- The fallback affects reading only. No code path writes plaintext. Writes are guarded by `read_error` and roll back the in-memory list if the file write fails.
- Strength of `wg_cpdata`: the engine's implementation is not in the local references. The game uses the same call for its own login preferences (`cryptLoginInfo`) and cache files, which indicates a protection layer, not an authenticated encryption scheme. Its strength and key scope are **unverified**. The UI text therefore says "protected with the game client's credential protection. This is not a guarantee of encryption."
- Logs: no code logs an e-mail or password. Exception messages in the Gameface handler are replaced with a generic label, and the `LOG.exception` traceback names the failing step only (`gameface/lobby/account_manager.py`).
- Analytics: the analytics modules do not reference the account store or its fields.
- Gameface: the password leaves the store only on an explicit "reveal" request, and is then carried in that window's view-model payload until cancel, save or close. The payload stays in the client process.
- Migration: no conversion of existing files is performed. Records are read as stored and rewritten, protected, on the next successful save. A failed read never overwrites the file.
- Deletion: a delete rewrites the file without the record through `atomicWrite`. `replace_file` removes the `.previous` backup after a successful replace, so no backup of the deleted record remains. This does not guarantee physical erasure on the disk.

**Findings and severity**

| # | Finding | Severity | Practical impact |
|---|---|---|---|
| 1 | Protection strength of `wg_cpdata` unverified | Medium (unknown) | If the layer is weak, a local user with access to the preferences folder could recover the stored passwords. The wording makes no encryption claim. |
| 2 | Plain-JSON fallback accepted silently at read time | Low | Only a file that was never written by the protected path reaches this branch. Its records are used as stored, and the next save protects them. No plaintext is written by Driftkings. |
| 3 | Revealed password stays in the window payload until cancel, save or close | Low | In-process only; requested by the player. |
| 4 | Deletion does not guarantee physical erasure | Low | Standard filesystem behaviour. |

No finding shows a plaintext write, a credential in logs, or a transmission of credentials to analytics or a third party.

**Corrections**

- No runtime code was changed. None of the findings requires a correction that is small and clearly justified. Removing the fallback would make any legacy file unreadable, and the repository does not show whether such files exist.
- Tests added (`tests/runtime/lobby/test_account_manager.py`, class `AccountStorageSecurityTests`): protected writes go only through the protection function; a plain-JSON read is not rewritten as plaintext; deletion removes only the chosen record and leaves no backup.

**Owner decisions needed (not implemented)**

- Whether to migrate a fallback-read file to the protected format immediately, and whether to tell the player when that happens. This needs new text in 18 catalogues and a startup write.
- Whether to tell the player when protected storage is unavailable at read time, not only at save time.

**Owner decisions (accepted 2026-11-26):** preserve the current Account Manager implementation; preserve the native `BigWorld.wg_cpdata` protection; preserve the legacy JSON read fallback; no automatic migration on startup; no Windows DPAPI; no additional executables or dependencies; no redesign of credential storage. No claim of verified cryptographic strength is made.

**Verified in this review:** the legacy JSON fallback is read-only, and nothing is written in plaintext. No plaintext write path was identified. No credential is logged or transmitted to analytics. Failures are safe: a read failure blocks writes and preserves the original file, and a save failure rolls back the in-memory records. Focused lobby runtime suite: 125 tests passed, including the three synthetic-credential contracts added in this phase.

**Remaining limitations (not confirmed vulnerabilities):**

- The protection strength of `wg_cpdata` has not been verified in the engine; this is the main residual risk.
- The fallback has no documented origin in this repository, so its legacy use is unknown.
- Physical erasure on delete is not guaranteed.

### Settings panel multilingual font rendering (Phase 10.1)

**Status:** resolved for the reported symptom. The owner reported 10 of 10 manual visual validation points passed on development candidate `0.1.8-beta.4`, target `ct996`, mode `dev`, WOTMOD `build/runs/20261126T051702Z-e07b53bf/output/driftkings.wotmod`, SHA-256 `718160359d5558d011f2e924397d49294b8db6daf55df8f5e46ac9a73e0c36f1`. Thai passed visual validation with no additional Thai font.

**Original issue:** in the settings panel, language options were invisible and some interface text was missing for Japanese, Korean, Simplified and Traditional Chinese, and Thai.

**Failed approaches (do not repeat without a specific technical reason):**

- Adding Windows system fonts (Tahoma, Leelawadee UI, Microsoft YaHei and similar) to the font stack. No effect.
- Selecting the font only by setting the document language and removing the local Warhelios `@font-face` rules. No effect.

**Working solution:**

- The five native Wargaming font files are registered explicitly under distinct DK-prefixed families in `mod/res/gui/gameface/mods/driftkings/settings_window/css/panel.css`:
  - `DKWarhelios`: `coui://gui/gameface/fonts/Warhelios-Regular.ttf` (400) and `Warhelios-Bold.ttf` (700).
  - `DKWarheliosJA`: `WarheliosJA-Medium.ttf` (400) and `WarheliosJA-Bold.ttf` (700).
  - `DKWarheliosKO`: `WarheliosKO-Medium.ttf` and `WarheliosKO-Bold.ttf`.
  - `DKWarheliosZHCN`: `WarheliosZHCN-Medium.ttf` and `WarheliosZHCN-Bold.ttf`.
  - `DKWarheliosZHTW`: `WarheliosZHTW-Medium.ttf` and `WarheliosZHTW-Bold.ttf`.
- The files come from `res/packages/gui-part1.pkg` to `gui-part4.pkg` under `gui/gameface/fonts/`. Read-only inspection established their presence; do not bundle any external font.
- Whole-panel text is selected by `html[lang=ja|ko|zh_cn|zh_tw]` rules in `panel.css`. `app.js` sets the document `lang` attribute from the schema language.
- Each language dropdown option, and the selected value, is given its own language's family by `DK.languageFamily` in `core.js`, through `controls.js`. This works independently of the document language.
- Thai has no Thai-specific native font. Base `DKWarhelios` is used for Thai and was accepted by the owner.
- `zh_tw.yml` had simplified-only characters in nine values, which the Traditional font cannot draw. They were replaced with Traditional forms. Keys are unchanged. This was a character-map correction, not a full terminology review.

**Evidence, kept separate:**

- *Owner-reported runtime observation (manual, in game, on `0.1.8-beta.4`):* 10 of 10 validation points passed.
- *Source contracts (automated):* static tests in `tests/runtime/settings/test_locale_resources.py` (`SettingsFontFallbackTests`) check the registered files, families, language mapping and absence of the diagnostic overlay. Locale validation tests cover catalogue fallback and language selection. Frontend settings suites pass and ESLint is clean on the changed scripts.
- *Cleaned source after diagnostic removal:* the temporary `FONT_DIAGNOSTIC` overlay was removed after validation. The cleaned source has **not** been compiled into a WOTMOD and manually validated as a new artifact. Record this distinction.
- *Unverified internal engine behaviour:* how the Gameface engine maps `html[lang=…]` to the native variants was not established. The mechanism is accepted on runtime evidence only.
- *Not verified:* exhaustive glyph coverage of every catalogue string, and native translation review of the 18 catalogues.

**Diagnostic:** a temporary in-panel overlay (`FONT_DIAGNOSTIC`) existed only in `0.1.8-beta.4`. Do not reintroduce it in production code; add a separate temporary diagnostic only for a new, specific investigation.

### Battle loading table layout (Phase 10.2: complete with documented limitations)

**Status:** closed with documented limitations, after owner runtime validation of the final development candidate `0.1.8-beta.15`, target `na1010` (NA #1010, client revision `2671446`, reference snapshot `2.4.2.5537`). WOTMOD `build/runs/20261127T215612Z-762d2a26/output/driftkings.wotmod`, SHA-256 `1b0b5803603cdd5b6504121b03e49fbbb1a99a3e4031ba5d4a2bdbb1c02a1d55`. No visual or functional change is authorised within this phase.

**Evidence kinds (kept separate):**

- *Static source contracts:* `tests/runtime/battle/test_loading_layout.py` checks that the renderer source keeps the agreed structure (occupied-bounds placement, shared cursor, named header bindings, background host, TAB isolation, state-only writes). They do not execute ActionScript.
- *Arithmetic-model tests:* the same file replays selected column and band arithmetic with plain numbers. They confirm arithmetic, not rendering.
- *Compilation:* `battle_flash` compiled without errors for `0.1.8-beta.15`.
- *Automated regression suites (this repository, `0.1.8-beta.15`):* runtime 923 passed; build 574 passed and 2 skipped; artifact suite passed with its 2 existing skips; configuration validator exit 0.
- *Owner-reported runtime validation (manual, NA #1010, in game):* normal beta.15 loading without visual regressions: PASS. Independent extra fields: PASS. Intentional overlay extra fields: PASS. Disabled configurable native elements: PASS. Native interface restoration: PASS. TAB statistic form: PASS. 1920×1080: WAIVED BY OWNER, NOT VERIFIED. Frontline: WAIVED BY OWNER, NOT VERIFIED. Reported failures: 0. Waivers apply to this phase only and do not replace future release validation.

**Dynamic column architecture.** `flash_source/battle/src/driftkings/battle/components/ratings/tablerenderer.as` lays out each side as one cursor walk outward from the shared contour anchor. Present columns (prestige, class, vehicle text, nick, badges, squads) take their shared width plus one gap; disabled columns take no space. Widths come from the effective configuration and formatted content, and are cached with the widths. Every native element is placed by its occupied bounds, not its origin, so mirrored native components are handled. All writes go through `nativestate` (`setValue`, `base`, `restore`), so no offset accumulates. Asynchronous rating statistics use a high-water reservation estimated from the configured format; the estimate is never displayed.

**Extra fields.** A field lying fully inside the contour span is an *intentional overlay*: it keeps its configured position and reserves nothing. A field outside the contour reserves a horizontal band only if it vertically intersects at least one row of its side; the table then expands outward. A field partly over the contour edge is *ambiguous*: it keeps its configured position, is counted in diagnostics as a conflict during development, and is reserved only if it intersects a row. No field is moved, no configuration is rewritten, and no setting was added. Validated by owner runtime (independent and overlay: PASS).

**Native header bindings.** Team headers (`team1Text` ally, `team2Text` enemy) are found by a bounded search of the owner's ancestors. Header icons are bound by explicit name: ally `leftSquad` and `leftTank`; enemy `rightSquad` and `rightTank`. They move with their header by the same delta, from base positions. A missing name is skipped and nothing else is moved. The enemy binding was confirmed by the 21:47 runtime log (`rightTank` and `rightSquad` moved with the enemy header). The ally icon movement was not confirmed by a logged sibling listing, so it is not independently verified.

**Adaptive background.** Two gradient Shapes (one per side) are inserted directly above the native table background in its parent, so they sit below the headers and icons and above the native artwork. Core opacity 65%, outer fade 24 px outside the occupied content, inner fade limited to half the centre gap. The background follows the exterior edge (including independent extra fields) and covers the header row. Redraws happen only when the geometry key changes. The colour is not sampled from native artwork.

**Viewport fallback.** Overflow is measured against the stage limits. If the normal gutter overflows a side, that side is recomputed with a 2 px gutter; the result is deterministic and reversible. No font shrinking, no truncation, and no statistic is hidden. Oversized arbitrary configurations are not guaranteed to fit every viewport; overflow is reported in `layoutOverflow`.

**Native restoration.** `ratingscreens.as` calls `state.restore()` and `tables.restoreBackground()` when the loading view has no rows. Background Shapes are removed from their parent, and cached header and icon references are dropped at the same point.

**Accepted cosmetic limitations.** The native own-player highlight (`selfBgAlly{N}`) keeps its original 325 px width and is not extended to the expanded row; the sprite cannot be widened safely without scaling its artwork. The background colour is not sampled from Wargaming artwork. Header tank icons follow their header; this layout was accepted without separate review.

**Diagnostics removed.** The temporary `loadinggeometry.as` diagnostic, its header-sibling and row-child probes, its test file and its diagnostic-only assertions were removed after runtime evidence was collected. No diagnostic code or string remains in the battle source or the artifact.

### Crew Management: native Barracks progression (Phase 10.3.1)

**Status:** owner visual validation PASS on NA #1010 for the final candidate `0.1.8-beta.19`, WOTMOD `build/runs/20261127T232938Z-8ac57c01/output/driftkings.wotmod`, SHA-256 `50aba250e70c7a7611b104bdd27a55af27ce560cd55e8487926d5f46d0aac655`. Owner-confirmed: XP cyan, estimated battles green, neutral separator, insufficient-history indicator, "Choose a perk" green, both values on one line, portrait unobstructed, native card dimensions preserved, values consistent with the crew tooltip, no overlap with hover actions. Functional checks not confirmed by the owner: individual configuration toggles, restoration when disabled, search, filters, sorting, card reuse and scrolling. Languages other than the tested one and other realms are not verified.

**Native integration.** The progression is written into the native Barracks card's information container (`Content_base_*`, the container that renders the `additionalContent` position after the skills row). The former absolute overlay (`top:86rem`, 65% black background) is removed. The card keeps its 300×247rem size, its 122rem portrait and its grid. The script (`mod/res/gui/gameface/mods/driftkings/crew_details/details.js`) finds the card through the native `data-dk-barracks-*` attributes added by the NA #1010 Barracks bridge patch.

**Single-line semantic presentation.** Each visible value is one segment, using the existing semantic classes: XP `#00FFFF`, estimated battles `#28F09C`, separator and unavailable indicator `#8C8C7E`, ready and complete `#28F09C`. A missing estimate is a neutral dash, never zero. The full wording stays in the native tooltip. Segments are built with `createElement` and `textContent` only; no `innerHTML`.

**Final rendering approach.** A horizontal flex row (`display:flex; flex-direction:row; flex-wrap:nowrap; white-space:pre`) with independent non-shrinking flex children, the pattern of the existing vehicle carousel fields. The container width is fixed at 200rem; `text-overflow` is not used because it does not apply to a flex container. The box keeps `pointer-events:none`.

**Preserved calculations.** XP and estimated-battle calculations, the progression payload (`lines`, `kinds`), configuration keys and defaults, localization, and the NA #1010 bridge manifest are unchanged. The protected calculation sources (`crew_progression_model.py`, `crew_details.py`, `core/crew_progression.py`, `lobby/crew_progression.py`) are byte-identical to the committed baseline. Any future change to them needs the recorded owner revision flow in `tests/support/baselines.py`.

**Historical reference.** Spoter Crew Extended v6.04 was used as a visual and behavioural reference only (semantic colours; the native skill-cost API). No Spoter code, hooks, dependencies or premium adjustments were imported.

**Lesson (beta.17 and beta.18).** Synthetic DOM tests check the script's logic and the stylesheet text only. They do not establish Gameface layout compatibility. Beta.17 (spans in a block line) and beta.18 (explicit inline spans) passed the synthetic tests and failed in game: only the first value was visible. Only the owner's in-game validation established the flex correction. Future layout changes need runtime validation before they are described as working.

**Known documentation note.** A comment inside `details.js` still describes the line as "inline segments". The rendering is the flex row above. The comment was kept unchanged so the validated artifact remains identical to the source.

### SettingsLab final preview simplification (Phase 10.3.2, owner-accepted)

**Status:** owner approved development candidate `0.1.8-beta.22` on NA #1010. The final SettingsLab design is accepted and no further visual changes are planned. The owner's individual runtime results are not recorded here. WOTMOD `build/runs/20261128T010304Z-933b1943/output/driftkings.wotmod`, SHA-256 `db7d1754bee11c3e883b4eef2a9295270e5181d9ffbc612c2ec9f41fb7f9615c`.

**Owner decision.** Only the Minimap and Vehicle Markers keep a standalone Live Preview. The HUD, carousel and hangar standalone previews, their controls, placeholders and informational messages are removed (`settings_window/js/hud.js` and `test_live_preview.js` deleted; `carousel.js` reduced to the macro evaluator).

**Retained inline previews.** Rich-text formatting, macro and Battle Performance/Results formatting, Vehicle Health style thumbnails (one fixed 79% demonstration sample, `HEALTH_SAMPLE` in `controls.js`) and carousel inline field examples. `richtext.js` was not redesigned.

**Horizontal formatting correction.** Each logical line is a flex row (`display:flex; flex-direction:row; flex-wrap:nowrap; white-space:pre`) with non-shrinking inline segments, so mixed-colour values such as WN8/EFF/DIFF stay on one line. Explicit breaks (`<br>`, `<br/>`, newline characters) are kept.

**Sample macros.** `{wnx}`, `{xwn8}` and `{c:wnx}` resolve in the sample preview (covered by `test_rich_text_preview.js`); unsupported macros are marked, not silently dropped.

**Development warning.** The construction banner (`panel.constructionNotice`), its element, its reserved space and its CSS are removed.

**Localization.** Obsolete preview and banner keys (`panel.constructionNotice`, `panel.hud.*`, `panel.live.disabled|nonVisual|alt`) are removed from all 18 catalogues. Catalogue parity passes with zero untranslated keys (`build_tools/validate_locales.py`).

**Narrowly approved native catalogue revision.** Removing `hud.js` changes the settings-window script list, so the `DriftkingsModSettings` entry differs from the native baselines of `native_crew`, `native_carousel` and `native_marks`. The owner authorised exactly this entry. `tests/fixtures/native_baselines.json` records `approved_catalog_revisions` with the historical hash `8b39688a…` and the approved hash `394ec57b…`. `changed_catalog_entries` in `tests/support/baselines.py` skips an entry only when both hashes match exactly. Historical hashes are never replaced, and there is no wildcard or automatic approval. `tests/build/test_own_window_catalog.py` now expects 334 packaged assets instead of 335, because `hud.js` is no longer packaged. Negative checks on temporary fixtures confirmed that the exact approved revision passes and that a different current hash, a mismatched historical hash, an altered baseline and an unrelated modified entry are all reported.

**Sizes (tracked files against `df8427a1`).** 34 files: 147 lines added, 933 removed. The new rich-text regression test `tests/frontend/settings/test_rich_text_preview.js` adds 78 lines. Localization accounts for 162 removed lines (9 per catalogue).

**Validation.** Frontend 32 suites passed; ESLint 0 warnings; localization parity passed with 0 untranslated; build suite 574 tests passed with 2 pre-existing skips; artifacts suite 9 tests passed with 2 pre-existing skips.

**Synthetic versus Gameface validation.** The frontend suites use a synthetic DOM (`tests/support/frontend/dom_fixture.js`, Node `vm`). They check structure, logic and stylesheet text. They do not establish Gameface layout. The horizontal-row correction and the removal of the banner were validated only by the owner's in-game testing of candidate beta.22.

**Remaining limitations.** The Python presenter still emits a `carouselPreview` payload (`settings/panel/presenter.py`) and a runtime test covers it. The JavaScript no longer reads it. Removing it would change Python sources and require a rebuild, so it is retained. The 1920×1080 and Frontline checks stay owner-waived from Phase 10.2.

### Phase 11.6: official defaults and visual identity (candidate 0.1.8-beta.23)

**Philosophy.** Clean by default, powerful by choice. The owner approved the five default-review stages (General, Battle, Team Panels and Battle Loading, Minimap and Vehicle Markers, Hangar). The distributed defaults are simpler; every option and customisation remains available.

**Source and generation.** `res/configs/driftkings/default/*.json` is the source. `python build_tools/generate_defaults.py --write --refresh-snapshot` regenerates `mod/res/scripts/client/driftkings/settings/default_values.py` and records the source hashes in `build_data/defaults_snapshot.json`. Neither generated file is edited by hand. Only 85 leaf values changed, each traced to an approved decision by a per-path semantic diff against the previous commit.

**Existing users.** A saved profile keeps its explicit values. The loader merges defaults only for missing keys (`settings/store.py` `merge`), and lists are replaced as a whole, so an existing carousel `extraFields` array is never mixed with the new one. A profile is written from the new defaults only when its file is absent, and voluntary reset uses the new defaults (`settings_data.defaults`). Verified by `tests/runtime/settings/test_approved_defaults.py`.

**Major decisions.**
- Clock: the decorative background image entry is removed; hours and minutes at size 28, date at size 15, weekday removed, right alignment kept. The asset file remains.
- Battle performance: live format `WN8` only; results format `WN8 | XTE`; text lock on, size 14.
- Opt-in: Account Manager, clan reward collection (purchases still separately off), repair controls, third-person zoom, server turret sync, gun traverse limits, artillery blast radius, target information, high caliber progress, battle statistics, aiming countdown, shell flight time. Account Manager, clan reward collection and repair controls are Custom-only (see the installer preset decision below).

**Installer preset decision (owner-approved, final).** Recommended is the default type and writes no configuration overrides, so it follows the approved distributed defaults. Complete (`installer/setup/presets.json`) enables only nine additional default-off modules: aiming countdown, artillery blast radius, battle statistics, gun traverse limits, high caliber progress, server turret sync, shell flight time, target information and third-person zoom. Account Manager, clan reward collection and repair controls are not enabled by any preset; they remain selectable under Custom and in SettingsLab. `purchaseProgression` stays false and Remove Fog stays disabled under every preset; no preset writes either key. Verified with the installer's own `partial_choices` logic and `tests/build/test_installer.py`. No WOTMOD content depends on the installer preset file, so the candidate is unchanged.
- Consumer-verified changes: `battle_preferences.inBattle` gates the battle clock; `vehicle_health.style` 7 is `ammo_driftkings`; `sixth_sense_alert.userSound` off leaves the native warning intact (`battle/sixth_sense_alert.py`); the marker text field `enabled` is honoured by `VMFields.as`; `profile_ratings.showUnavailableWN8` hides only the WN8 item.
- Minimap: nearby indicator off (not the native proximity circle); shell circle off; hull line off; circle alpha 80; labels avoid overlap.
- Vehicle Markers: the normal-marker rating field is disabled through `def.rating.enabled`; the definition remains for customisation.
- Carousel: battle count, hit ratio and tier range fields disabled by `enabled: false` (identified by asset and macro); the damage value drops the expected-damage suffix; top-level slot switches off.
- Hangar and crew: no Barracks, XP or battle-estimate calculation change; advanced statistics footer off; coloured tank name off; WN8 unavailable hidden; auto-return off.

**Not implemented (owner decision needed).**
- `battle_marks_of_excellence.showTargets: false` was not applied. The marks renderer computes `showRequiredDamage = gameface.showRequiredDamage AND showTargets` (`gameface/battle/battle_marks_of_excellence.py`), so the change would hide required damage, which the approval forbids. `gameface.showTargetDamage` was left unchanged.
- `showUnavailable: false` was not applied to `team_panels/battleloading.json`, `statisticform.json` or `playerspanel.json`. The consumer (`flash/battle/player_ratings.py`, `resolvedScreen`) sets `enabled: false` on the whole loading, TAB or player element for an unavailable player, which would hide players.
- `team_panels/general.json` `hpVisibility` is `hold`; `playersPanel.removeHealthPoints` stays `true`. The Flash renderer (`PanelRenderer.as`) uses it to hide the native HP bar, which is what prevents a duplicate bar.
- Carousel extra fields are exposed in SettingsLab (`settings/definitions/lobby/vehicle_carousel.py`): every property present in an extra field gets a control, so `enabled` appears as a checkbox for the five fields disabled in Phase 11.6 (battle-count icon and value, hit-ratio icon and value, battle-tier range). Their values persist through `vehicle_carousel_store.py` into `carouselnormal.json`. Reactivation was checked with the real definitions and a path write; the field list is unchanged.

**Remaining limitations.**
- The Python presenter still emits the `carouselPreview` payload (retained, per the phase instructions).
- Clock spacing after removing the background entry, and the carousel field layout with five fields disabled, need in-game confirmation.
- Frontend tests use a synthetic DOM and do not establish Gameface layout.

**Tests changed to match the approved defaults.** Behaviour tests that load a shipped module now set its `enabled` (or `sound`) explicitly as a precondition: camera, artillery, high caliber, enemy spotting, repair controls, clock, minimap, clan consent, marker editor, installer. The installer disabled-choice test uses a default-on module, and the sixth-sense option test expects `userSound` off by default. These are old-default expectations, not behaviour changes.

**Configuration audit and cleanup (addendum).** The configuration tree was audited against every consumer: Python and Flash loaders, Gameface resources, installer and updater, the generator, and tests. Removed as OBSOLETE or REDUNDANT:
- `res/configs/driftkings/default/minimap_enhancements.json`: a stale top-level copy of the minimap sections (it had diverged in `nearby`, `labels`, `circles`, `lines`, `minimapSchema`). The runtime reads `minimap_enhancements/minimap.json` and its siblings. The installer now uses `minimap_enhancements/minimap.json` as the minimap section's switch file, so its unchecked choice reaches the file the runtime reads; the earlier top-level file was never read by the runtime.
- `battle_statistics.json` `compareValuesColor` and `tech_tree_marks_of_excellence.json` `techTreeHeight|Width|X|Y`: no consumer in any tracked source tree, and no dynamic name construction.
- `settings_window/assets/mods/autoaimopt.svg`: unreferenced; the mod icon map resolves every other icon by name.
Kept (classified): OPTIONAL: the clock background image (`clockbg.svg`, a user-selectable clock asset and tooltip example); all disabled-by-default modules and their configurations. ACTIVE: every other default file, `load.json`, the palette files, the small carousel, the sound-bank loader, the team-panel profiles, the `gen_resources` declarations (validated as an exact set against the catalogue). COMPATIBILITY: the vehicle-marker legacy readers (`vehicle_markers_store.py` `LEGACY_FILES`) and the locale legacy paths, both used to migrate older user files. UNCERTAIN (kept): the team-panel keys built by concatenating a base name with `Left` or `Right` (the consumer composes them at runtime); `res/sound_bank_wwise/` (Wwise authoring project; the shipped bank is `mod/res/audioww/`; its WAV originals are source material). Runtime cache names (`auto_prev_crew.json`, `refresh-state.json`, `notified.json`) are user data and are not repository files.

**Candidate.** `0.1.8-beta.23`, na1010, dev (final, after the configuration cleanup). WOTMOD `build/runs/20261128T020808Z-569d9da4/output/driftkings.wotmod`, SHA-256 `8b80304138a38e24ef8ba703f950595f894922adfbd49d8ed6408b240e05a7e6`. All 53 source JSON hashes are present in the packaged `default_values.pyc`; `autoaimopt.svg` and the superseded minimap copy are absent. Package size 14,024,178 bytes (previous build 14,024,905 bytes).

**Owner final approval.** The owner approved the new distributed defaults, the configuration cleanup, the technical exceptions (`showTargets` true, `showRequiredDamage` true, `showTargetDamage` preserved; `showUnavailable` true on Team Panels, TAB and Battle Loading, with `profile_ratings.showUnavailableWN8` false) and the installer preset decision above. Candidate 0.1.8-beta.23 is approved for manual validation.

**Phase 11 closure.** The owner accepted Phase 11 within its defined scope (1.1 General, 11.2 Battle, 11.3 Team Panels and Battle Loading, 11.4 Minimap and Vehicle Markers, 11.5 Hangar, and 11.6 implementation, configuration cleanup and installer preset adjustment). Owner-reported manual validation on NA #1010 for candidate 0.1.8-beta.23: 21/21 PASS (configuration 3/3; hangar 5/5; battle 6/6; team panels and minimap 4/4; stability 3/3). These are owner observations, not independent automated evidence, and they do not cover untested realms. Accepted candidate: `build/runs/20261128T020808Z-569d9da4/output/driftkings.wotmod`, SHA-256 `8b80304138a38e24ef8ba703f950595f894922adfbd49d8ed6408b240e05a7e6`, 14,024,178 bytes. The installer preset adjustment does not change the WOTMOD. Approved technical exceptions: Battle MoE `showTargets` stays true (so required damage stays available); Team Panels, TAB and Battle Loading `showUnavailable` stays true so players are never hidden; `profile_ratings.showUnavailableWN8` is false. Final installer preset: Recommended is the default and follows the distributed defaults; Complete enables exactly nine additional modules; Account Manager, Clan Reward Collection and Repair Controls are not enabled by any preset and remain selectable under Custom and in SettingsLab; Remove Fog stays disabled by default; progression purchases stay disabled by default. Deferred and still open: isolated Windows Setup compilation and execution; actual Inno component-selection behaviour; installer minimap deselection end-to-end; updater and rollback release gates; realm compatibility beyond the tested NA candidate; Phase 12 performance and regression work; removal of the residual `carouselPreview` presenter payload (Phase 12). Deferred release gates are not complete. CI for the consolidated commit: pending until confirmed.

**Owner validation.** Fresh profile shows the simplified clock and no weekday; battle performance live and results lines; no Account Manager, repair or zoom modules active by default; carousel shows only win rate, damage and mastery plus marks; ALT shows custom HP only while held; minimap shows no nearby indicator and no hull line; markers show no rating in normal mode; an existing profile keeps its previous values; reset to defaults returns the approved values.

### Phase 13.4 and 13.5.1: shared production architecture and development candidate 0.1.8-beta.24

- **Architecture.** EU, NA, ASIA and CN are production realms of one Wargaming codebase. CT is the development and testing reference. RU, PT_RU and Lesta are outside project scope. One compiler, one installer and one WOTMOD are the target whenever technically compatible. Gameface receives its own review later.
- **Independent identities** (`reference.production_clients`, all on client revision 2671446): NA 1010 (2.4.2.5537), EU 1007 (2.4.2.5534), ASIA 1006 (2.4.2.5532), CN 1005 (2.4.2.5531). CT 996 is revision 2660091 and is development only.
- **Profiles.** NA1010 is the reviewed shared profile. EU is `alias_of: NA`, overriding only `sources/version.xml`. The obsolete EU-to-NA999 association and the EU 1000 waiver are removed. ASIA and CN have no production profile yet, so their builds are refused until their own evidence is recorded.
- **EU technical evidence** (`docs/releases/0.1.8-beta.24-eu1007-inputs.md`): 10/10 reference hashes, 8/8 SWC libraries and embedded SWFs, 13/13 original Gameface inputs, 13/13 patched outputs, matching native vehicle-marker SWF, no `res_mods` shadows. This is verified native-resource compatibility only. It is not owner approval, a release waiver or runtime validation. EU runtime validation is pending.
- **Verified NA/EU native resources.** Python references, SWC libraries and embedded SWFs, the 13 Gameface inputs and outputs, and the native lock are byte-identical between NA and EU as verified above. The five native module references resolve identically in NA, EU, ASIA and CN (`constants`, `items.vehicles`, `wg_async`, the comp7 sound controller). `BigWorld` is engine-provided.
- **Remaining ASIA and CN verification.** Their installed clients were not available in this phase. Their Gameface inputs and native vehicle-marker SWF are unverified. No ASIA or CN runtime compatibility is claimed.
- **Gameface descriptors.** `client_revision` is corrected in `carousel_bridge` and `crew_tooltip_bridge`: 2671446 for NA1010, 2664941 for NA999. No validator reads the field. Hashes and anchors are unchanged. Gameface review is pending.
- **CN statistics protection.** `userRegion()` returns no region on a CN client. `Events.request(None)` returns `None` before any URL is built. The statistics loader starts no worker and schedules no retry for an account with no region, so CN produces no request to EU, NA or ASIA statistics APIs. Local statistics (`captureOwnStats`, native dossiers) still apply, and accounts without external data are still displayed. Account Manager stays disabled by default. No CN authentication domain is added.
- **Offline signing workflow (Phase 13.6.1).** Compilation and signing are separate. `promote_release.py build --stable X.Y.Z --target T --unsigned` compiles, attaches the installer, runs the artifact suite and writes unsigned evidence to `build/runs/<run>/evidence` (`unsigned-candidate.json`, `unsigned-SHA256SUMS.txt`). It reads no signing material and stops before signing. The owner signs the folder offline with `sign_release.py --key <offline key file>`. `promote_release.py finalize --stable X.Y.Z --target T --folder build/runs/<run>/output` then verifies the signed candidate against that evidence, writes the build stamp and promotes it once. It compiles and signs nothing. The combined `build` without `--unsigned` remains a legacy route that needs the key on the build host. The checksum inventory now ignores only the signature files and the build stamp, because each has its own check. Previously the real promotion chain could not pass `verify_checksums` after signing.
- **Candidate 0.1.8-beta.24 (development, not signed, not published).** Built once with `compiler.py --mode dev --target na1010 --version 0.1.8-beta.24 --channel beta --expect-realm NA`. Run `build/runs/20261128T055711Z-655fe73b/output/driftkings.wotmod`, 14,024,325 bytes, SHA-256 `25498ebc2c6fbf4648d3adac27553ee67574c882640474d052c1428c41175f09`. Status: `success`; `meta.xml` version `0.1.8-beta.24`; channel `beta`; source client NA 1010 / 2671446; runtime realms EU and NA. ASIA and CN are not declared as verified compatibility.
- **Artifact validation.** Artifact suite: 9 tests, OK, 2 skipped. The skips are historical reference packages that are not present (`DK_TEST_REFERENCE_WOTMOD` and `build/reference/fase3c-*`), and they are unrelated to this change. Entry comparison with beta.23 (642 entries in each): the only content changes are `meta.xml` (version string), `driftkings/__init__.pyc` (version constant), `core/player_ratings.pyc` (CN statistics guard), and two Flash SWFs whose uncompressed content differs only in a 3-byte build-timestamp field (`driftkingsbattle.swf` and `driftkingspanels.swf`). The other 306 `.pyc` entries differ only in their 8-byte header. `default_values.pyc` and the Remove Fog, Account Manager and progression defaults are unchanged.
- **Compilation.** The build log reports 308 Python modules compiled for `0.1.8-beta.24, beta`, the native and Flash generators built, and no failures. The beta.23 candidate (`8b80304138…`) is preserved unchanged.
- **Owner acceptance of 0.1.8-beta.24 (Phase 13.5.2).** The owner confirmed manual validation of the same artifact on both realms. NA1010: 8/8 PASS (owner-reported checklist results). EU1007: PASS, explicitly confirmed by the owner; individual EU checklist results and logs were not provided and are not recorded here. No additional regressions were reported. Runtime realms: EU and NA. ASIA and CN remain pending native-resource and runtime verification and are not claimed. The EU1007 technical evidence document is a technical record, not a release waiver or validation record. No release, signing or stable build has been performed.
- **Phase 12.** Deferred by the owner. No Phase 12 work has been performed.
- **Pending Gameface review.** The Gameface architecture and compatibility review is a separate later stage.

### Other pending work

- Corrected installer compilation and isolated executable validation.
- Isolated install and uninstall validation, and full updater and rollback validation in an isolated client copy.
- Real promotion-gate validation, only when the owner authorises a dispatch.
- Restoration of the live NA client, only when the owner authorises it.
- Owner decision on legacy directories with unique material: `build/debug/beta/0.1.7-beta.2` (unreferenced WOTMOD `f1735c37…`), `build/previous/` (WOTMOD `7b64e5e0…`, see `CT_COMPATIBILITY.md`), `build/installer/` (0.1.7-beta.2 Setup `a490ab1a…`), `build/experiments/`.
- Correction of existing visual defects, with focused and impact-proportional validation.
- Account Manager: no further work is planned. The native `wg_cpdata` protection strength remains an unverified limitation (see the Phase 9 review above).
- Native review of the translated moderation descriptions in all 18 catalogues.
- Standard WGMods moderation review before public distribution, and the official WGMods listing URL (not supplied).

### WoT 2.4.2.1 development closeout (2026-12-02)

**Owner accepted. Development closed. Candidate frozen.** The owner approved freezing the existing internal `0.1.9-rc.2` artifact at SHA-256 `a6e735972cb5a50ec746cb3fd47560bb69279acc820e2e436d43556c899d9410`. The digest was reverified at closeout. The accepted automated baseline is 2,562 passed and 4 skipped, and the exercised NA native scope is accepted with no established SettingsLab regression. This is a documentation-only development freeze of the existing bytes. Public release remains a separate owner decision. The accepted statistics modernization, verified HTTPS transport and WNX cache-only policy are retained.

The canonical snapshots at client revision 2672068 are EU #1011 (2.4.2.5544, `8020b25b12`), NA #1012 (2.4.2.5545, `23007cc824`), ASIA #1014 (2.4.2.5543, `a1207d9086`) and CN #1013 (2.4.2.5542, `978c29a6ec`). The installed EU client matches its snapshot. Installed NA still reports 2.4.2.0 #1010 (2671446). CT #996 remains historical. Exclude both `.wot-backup-2026-12-02` and `.wot-update-f708e3e7` from discovery.

EU #1011 native input evidence for the development profile covers ten reviewed reference paths, 13 Gameface inputs, eight SWCs with embedded SWF digests, and one native vehicle-marker SWF. No loose copies or versioned `res_mods` shadows were found for those assets. The carousel and BattleInfo bundles required updated injection anchors. The other 11 Gameface inputs matched their previous pins. The native marker moved teardown into `onDispose`, so the marker patch now selects the available lifecycle method and injects cleanup before native teardown. Selected Python and ActionScript dependencies matched across the EU, NA and ASIA snapshots, including the battle loading classes, marker classes, minimap entry, atlas constants, ribbons metadata, gun-marker factory and hangar presenter. Installed binary equivalence remains unverified beyond EU. The EU profile records technical input evidence for the internal candidate. Runtime validation and release approval remain pending.

The internal development candidate is `../Release_Evidence/archive/runs/20261202T155425Z-4361e183/output/driftkings.wotmod` (archived; 0.1.9-rc.2, 14,032,243 bytes, SHA-256 `a6e735972cb5a50ec746cb3fd47560bb69279acc820e2e436d43556c899d9410`). The compiler verified 308 Python 2.7 modules and 35 components. All 13 packaged Gameface output hashes match the EU descriptors. The archive has the same 642 entry paths as 0.1.9-rc.1. Ignoring Python bytecode headers, changes are limited to package and Python version metadata, the two Gameface bundles and the native marker SWF. The first compilation stopped at the marker disposal hook before creating a WOTMOD. No installer or distribution archive was built.

Automated validation recorded 629 build tests passed with 2 skipped, 947 runtime tests passed under each of Python 3 and Python 2.7, 32 frontend suites passed, and 7 artifact tests passed with 2 skipped. The skips cover a historical installed-client test, POSIX descriptor support and two unavailable historical artifact references. The installer payload tests exercised the `mods/2.4.2.1/` destination. Native installer execution and end-to-end updater validation remain pending.

**EU installation (2026-12-02).** The owner authorized EU installation while closed. The EU client reported 2.4.2.1 #1011, revision 2672068. The active `mods/2.4.2.1` and `res_mods/2.4.2.1` trees contained only their readme files, with no prior package or conflicts. The accepted WOTMOD was installed at `mods/2.4.2.1/driftkings.wotmod` and its size and SHA-256 matched the accepted candidate. The rollback baseline is an absent package. There were no prior bytes to back up. Restoring that baseline requires separate authorization to remove just this verified file while EU is closed. Configurations, caches, refresh timestamps and earlier version directories were untouched.

**NA installation (2026-12-02).** The installed NA client reports 2.4.2.1 #1012, revision 2672068. All 22 native inputs matched the EU pins byte-for-byte, including 13 Gameface inputs, eight SWCs and their embedded movies, and the marker SWF. The owner authorized installation while NA was closed. The active mod and loose override trees contained only their readme files. The rollback baseline is an absent package, with no prior bytes to back up. The accepted rc.2 WOTMOD was installed at `mods/2.4.2.1/driftkings.wotmod` and verified against the candidate size and SHA-256. The EU package digest and last-write timestamp matched before and after the NA installation. Configurations, caches, refresh timestamps and earlier version directories were untouched. Native runtime validation remains pending on both realms and uses the checklist below.

**Manual runtime checklist.** Mark each item tested with its result, untested, or unavailable. Cover startup and SettingsLab initialization, Holiday Ops and standard hangar where available, settings open and close, carousel, crew progression and Marks of Excellence. Across ordinary and simple loading where available, exercise team panels and TAB, marker HP updates, death and disposal, minimap, normal and artillery aiming, ribbons and High Caliber, battle results and return to hangar, then clean shutdown. Spread the checks across battles as needed. Observe XVM refresh only if naturally due and keep WNX cache-only. SessionStats alpha.9-finance.1 economic validation remains pending after its own 2.4.2.1 review.

**NA native review (2026-12-02).** The owner marked the gameplay checklist complete after the BT-5 random battle on Mines. The owner reported screenshots of hangar and carousel integration, vehicle statistics, native results ratings and return to hangar with DGI poc.16 and SessionStats alpha.9. `game.log` confirms rc.2 startup with 35 components and no initialization failures, native hangar plugin registration and re-registration, loading of nine Gameface battle panels, classic roster and TAB attachment, battle teardown and return to hangar, and Gameface results ready for the same arena. The installed rc.2 digest matched. Marker presentation applied and manager disposal ran. The reported counts (29 created, 12 individually destroyed, 17 still in the diagnostic set at manager disposal) do not establish per-marker cleanup. The marker movies were subsequently unregistered.

DGI logged successful SessionStats requests and three instance disposals with zero reported errors. SessionStats committed the battle result and reported native economics unavailable with `malformed_value`. The reviewed logs do not attribute that to SettingsLab. No SettingsLab Python traceback or Gameface error was identified. The client logged a Scaleform login popover error, Scaleform warnings and missing native particle assets.

WNX applied 1,008 cached entries in cache-only mode. There was no natural XVM refresh evidence. All six statistics cache and scheduler files predated startup, as did the inspected configuration files. This is timestamp evidence without a pre-session content baseline. The startup Windows-files helper was the only newer file in the SettingsLab directory. The client was still open when reviewed. Clean shutdown, separate simple-loading and hangar-variant coverage, SPG aiming, per-marker cleanup and naturally due refresh remain unverified. EU runtime validation remains pending.

**NA exercised scope accepted.** The owner accepted the reviewed BT-5 random-battle scope. No SettingsLab regression was established. Keep rc.2 unchanged.

**Marker teardown follow-up.** The 17 entries are marker IDs that did not pass through the observed Python `destroyMarker` hook. Native `MarkersManager._dispose` stops plugins and delegates to external Flash teardown. Its diagnostic after-hook pops the entire manager record before logging the size of that detached set. The later diagnostics-close line reports zero manager records and zero IDs to release. This is expected bookkeeping at manager teardown. The movie unregister lines confirm movie teardown.

On NA #1012, the rc.2 patch places `clear(marker)` at the start of native `VehicleMarker.onDispose`, ahead of native FX disposal and listener removal. It restores icons, clears injected fields, damage effects and health bars, and removes helper records. The logs do not enumerate execution for each marker or demonstrate a leak. If individual execution needs confirmation, the minimum observation is a surviving marker entering the existing disposal hook and releasing its helper state during a teardown already scheduled for validation. No dedicated battle or instrumentation change is required for acceptance of this scope.

**Remaining validation evidence.** The owner accepted these limitations as non-blocking for development closeout. Their evidence status remains pending:

- EU native runtime validation. Installed-resource and package verification are recorded above.
- Clean NA shutdown. Marker diagnostics closure is recorded above.
- SPG aiming and simple battle loading where available. Neither was verified in the reviewed NA random battle.
- Separate Holiday Ops hangar variant coverage.
- Naturally due production XVM refresh. The reviewed session supplied no refresh evidence.

## 11. Isolation and release safety

Test executable installers only in a disposable Windows environment with its own registry and drives. Discovery scans fixed drives and the registry. Use PowerShell argument arrays to preserve Inno Setup switches. Keep private signing material outside the checkout and preserve published artifacts and original validation evidence.
