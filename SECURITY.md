# Security policy

The latest release is [0.1.12 Stable](https://github.com/dkruben/Driftkings_SettingsLab/releases/tag/v0.1.12) for compatible World of Tanks 2.4.2.2 clients in EU, NA, ASIA/SEA and CN. Include the exact package SHA-256 and client region when reporting an issue.

## Supported versions

| Version | Channel | Supported |
| --- | --- | --- |
| 0.1.12 | Stable | Latest published release |
| 0.1.11 | Stable | Historical release |
| 0.1.10 | Stable | Historical release |
| 0.1.9 | Stable | Historical release |
| 0.1.8 | Stable | Historical release |
| 0.1.8-beta.24 | Development candidate | Not published |
| 0.1.7-beta.2 | Beta in development | Not published |
| 0.1.7 | Stable | Yes |
| 0.1.7-beta.1 | Beta | Update to 0.1.7 stable |
| 0.1.6 | Stable | Yes |
| 0.1.6-beta.1 | Archived beta | Update to stable 0.1.6 |
| Older releases | — | No; update first |

Stable 0.1.6 targets World of Tanks 2.4.1.1 on Wargaming EU, NA and ASIA. The beta in development, 0.1.7-beta.2, is not published. The published beta 0.1.7-beta.1 and the historical 0.1.6-beta.1 validation do not establish validation of 0.1.7-beta.2. Any published release package requires its own validation record before stable promotion.

## Reporting a vulnerability

Please do not open a public issue for a security problem.

1. **Preferred:** use [Report a vulnerability](https://github.com/dkruben/Driftkings_SettingsLab/security/advisories/new) on GitHub to send a private advisory.
2. **Alternative:** ask the author for a private conversation on the [Driftkings Discord](https://discord.gg/k2Stjv5fS5), without posting details in public channels.

Include the mod version, game version and region, the steps to reproduce and the impact you expect. Remove account names, passwords, tokens and other personal data from logs before sharing them. You will get an acknowledgement as soon as possible; fixes are released through the normal beta and stable channels.

## Signed updates

The in-game updater only installs releases whose `release.json` manifest carries a valid Ed25519 signature from a key built into the mod. The manifest pins the package size and SHA-256, and the download is checked against both before installation. A release without a valid signature is rejected. Clients older than this check must update once manually to receive it.

A stable release can follow a beta or go directly through the stable workflow. Each stable has its own build, signature and validation record. The `promotion.json` asset identifies the source commit and validation evidence. Stable `0.1.5` and older predate it; see [docs/releases/README.md](docs/releases/README.md).
