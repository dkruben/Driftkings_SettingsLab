# Project status

[0.1.12 Stable](releases/0.1.12-validation.md) was published on 27 December 2026 for World of Tanks 2.4.2.2. The [international package](../README.md#supported-regions) supports compatible EU, NA, ASIA/SEA and CN clients. The 0.1.11 installer was EU-only.

All 25 selected UI inputs matched across EU #1018, NA #1020, ASIA #1017 and CN #1019. The EU manual checks were waived. The other three regions had source verification. The signed 0.1.11 upgrade, rollback and retry passed in isolation. Post-publication checks used the actual GitHub responses with the packaged updater modules. Gameplay and in-game update checks remain untested. See the [architecture reference](AI_CONTEXT.md) for details.

## Historical snapshot from the 0.1.7 release cycle

- **Public release:** 0.1.7 (stable) for World of Tanks 2.4.2.0, validated for EU and NA.
- **Remove Fog (Phase 7):** functionally restored in development build `0.1.8-beta.1` (ct996, dev), SHA-256 `613447ace5747052559ddb7c74da48f23c344ffa163b0bd207de9970b1a8abd5`. The owner completed manual runtime validation (12 points, reported by the owner). OFF by default and opt-in only. Not part of the public 0.1.7 release; standard WGMods moderation review is still required before public distribution.
- **Open items:** corrected installer executable validation, isolated installation and uninstall tests, full updater and rollback validation, and real promotion-gate validation.

Earlier status history is preserved in the git history of this file.
