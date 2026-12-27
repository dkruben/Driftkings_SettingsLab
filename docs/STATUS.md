# Project status

[0.1.11 Stable](releases/0.1.11-validation.md) is the public release for World of Tanks 2.4.2.2. Its Windows installer accepts EU clients only. See the [compatibility table](../README.md#supported-regions) for regional coverage.

The 0.1.12 Stable candidate is in development. On WoT 2.4.2.2 the 25 selected native UI files match across EU #1018, NA #1020, ASIA #1017 and CN #1019. These file comparisons and simulated installations do not verify gameplay. The [architecture reference](AI_CONTEXT.md) describes the build and validation process.

## Historical snapshot from the 0.1.7 release cycle

- **Public release:** 0.1.7 (stable) for World of Tanks 2.4.2.0, validated for EU and NA.
- **Remove Fog (Phase 7):** functionally restored in development build `0.1.8-beta.1` (ct996, dev), SHA-256 `613447ace5747052559ddb7c74da48f23c344ffa163b0bd207de9970b1a8abd5`. The owner completed manual runtime validation (12 points, reported by the owner). OFF by default and opt-in only. Not part of the public 0.1.7 release; standard WGMods moderation review is still required before public distribution.
- **Open items:** corrected installer executable validation, isolated installation and uninstall tests, full updater and rollback validation, and real promotion-gate validation.

Earlier status history is preserved in the git history of this file.
