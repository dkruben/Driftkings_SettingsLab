# Driftkings SettingsLab for World of Tanks

Driftkings SettingsLab is a customizable, multi-regional interface modpack for World of Tanks.

Designed for EU, NA, ASIA and CN clients running compatible game versions.

**RU/Lesta clients are not supported.** Regional testing coverage may vary between releases.

Customize your hangar, aiming reticles, vehicle markers and battle statistics from one settings panel. Save profiles for different play styles and switch individual features on or off.

[![Latest release](https://img.shields.io/github/v/release/dkruben/Driftkings_SettingsLab?label=Latest%20release)](https://github.com/dkruben/Driftkings_SettingsLab/releases/latest)
[![0.1.11 Stable](https://img.shields.io/badge/0.1.11-Stable-brightgreen)](https://github.com/dkruben/Driftkings_SettingsLab/releases/tag/v0.1.11)
[![World of Tanks 2.4.2.2](https://img.shields.io/badge/World_of_Tanks-2.4.2.2-red)](#compatibility)
[![Project regions](https://img.shields.io/badge/Regions-EU_%C2%B7_NA_%C2%B7_ASIA_%C2%B7_CN-blue)](#supported-regions)
[![Discord](https://img.shields.io/badge/Discord-Community-5865F2)](https://discord.gg/k2Stjv5fS5)
[![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0-green)](licence)

---

## Download

**[0.1.11 Stable](https://github.com/dkruben/Driftkings_SettingsLab/releases/tag/v0.1.11)** is the latest public release for World of Tanks **2.4.2.2**.

> **Current installer limitation** — The 0.1.11 Windows installer accepts EU clients only. This includes the installer inside the Setup ZIP. The [0.1.12 Stable candidate](#0112-stable-candidate) is in development. There is no public 0.1.12 download. Check the [compatibility table](#supported-regions) before choosing a download.

| Download | When to use it |
| --- | --- |
| [Windows installer](https://github.com/dkruben/Driftkings_SettingsLab/releases/download/v0.1.11/Driftkings-0.1.11-WoT-2.4.2.2-Setup.exe) | Recommended for an EU installation or update. |
| [Manual ZIP](https://github.com/dkruben/Driftkings_SettingsLab/releases/download/v0.1.11/Driftkings-0.1.11-WoT-2.4.2.2.zip) | Install the WOTMOD yourself. The archive includes the default settings for new installations. |
| [WOTMOD only](https://github.com/dkruben/Driftkings_SettingsLab/releases/download/v0.1.11/driftkings.wotmod) | For existing installations with a compatible game version and saved settings. |

[SHA-256 checksums](https://github.com/dkruben/Driftkings_SettingsLab/releases/download/v0.1.11/SHA256SUMS.txt) · [Detached signature](https://github.com/dkruben/Driftkings_SettingsLab/releases/download/v0.1.11/SHA256SUMS.txt.sig) · [All releases](https://github.com/dkruben/Driftkings_SettingsLab/releases)

## What it offers

The standalone package includes its own Gameface and Scaleform integration. You can use it without installing another mod.

- **Battle** – custom player panels and team statistics, vehicle markers, performance ratings (WN8, EFF, WNX, XTE, XTDB and others), Marks of Excellence and High Caliber progress, vehicle health, minimap enhancements, spotted and assist notifications, Sixth Sense alerts and a battle log.
- **Aiming and camera** – third-person and sniper camera options, gun traverse limits, aiming reticles and countdown, shell flight time, armour-penetration indicator, artillery blast radius, server turret synchronization, autoaim target highlight and repair shortcuts.
- **Hangar** – vehicle carousel with statistics, crew progression, Marks of Excellence in the hangar and tech tree, service-record ratings, hangar preferences, an editable hangar clock and an account manager.
- **Utilities** – a footer launcher that opens the settings panel from the hangar, an optional clan-reward collector, a sound-bank loader and an optional, off-by-default fog-removal option (see below).

Ratings and progress figures are estimates. They do not predict battle results, awards or gun-mark progress. Vehicle-marker customization applies to regular battles. Special modes keep the native markers.

### Aiming reticles

Display the client and server reticles together while keeping your native server aim preference. Choose from six styles — Chevron, Arc, Needle, Diamond, Corners and Dash.

## Compatibility

### Supported regions

The project targets four production regions. Support describes the intended audience. The coverage column records what was checked for this release. The installer column below describes the **published 0.1.11** installer. A matching game version alone cannot establish compatibility with regional interface files.

| Client | Project support | 0.1.11 installer | Coverage and limitations |
| --- | --- | --- | --- |
| EU | Supported | Accepted | EU SD 2.4.2.2 #1018 supplied the build inputs. The owner waived further gameplay tests. |
| NA | Supported | Rejected | Outside the 0.1.11 validation scope. Compatibility with the current build remains unverified. |
| ASIA / SEA | Supported | Rejected | SEA is the historical name for ASIA. Outside the 0.1.11 validation scope. |
| CN | Supported | Rejected | Outside the 0.1.11 validation scope. Online player statistics are unavailable. |
| RU / Lesta (Мир танков) | Unsupported | Rejected | No official Driftkings installation or update support. |
| Common Test (CT) | Development only | Rejected | Use a matching test build. Production updates are disabled. |

The client region is independent of the interface language. For example, an EU client in Russian or Chinese remains an EU client.

### Tested environments

The [0.1.11 validation record](docs/releases/0.1.11-validation.md) covers the EU reference, automated tests and an isolated update from 0.1.10. Windows Sandbox tests used simulated game folders. The owner accepted the remaining EU gameplay risk. No in-game result is claimed for the signed package.

### Current release limitations

The 0.1.11 WOTMOD recognizes EU, NA, ASIA and CN at startup. Its Windows installer has a narrower region check. A manual copy does not establish that the native interface, markers or reticles will work on a particular regional build. The older loader also lacks the SEA alias. If your client is outside the tested scope, wait for a release with evidence for your build.

### Historical validation

[0.1.10](docs/releases/0.1.10-validation.md) and [0.1.9](docs/releases/0.1.9-validation.md) targeted 2.4.2.1. Version 0.1.8 targeted 2.4.2.0. These results belong to those builds only.

| 0.1.9 client | Evidence at the time |
| --- | --- |
| EU #1011 | Installed client and native inputs checked. |
| NA #1012 | Installed client and native inputs checked. The owner accepted the exercised gameplay scope. |
| ASIA #1014 and CN #1013 | Source review only. |

## Installation

Use a compatible World of Tanks client on Windows. The installer and the in-game update helper require Windows. For a manual installation, the WOTMOD and the supplied defaults are sufficient. Check the [signed checksums](#download) before installing.

Close World of Tanks, check the region and version, and back up `mods/configs/driftkings` before updating. If you have several clients, select the folder for the intended installation. Do not move an older WOTMOD into a newer game version folder.

### Option 1 – Windows installer (EU only in 0.1.11)

1. Download and run the [0.1.11 Windows installer](https://github.com/dkruben/Driftkings_SettingsLab/releases/download/v0.1.11/Driftkings-0.1.11-WoT-2.4.2.2-Setup.exe).
2. Choose your language and confirm the game folder (the one that contains `version.xml`).
3. Pick **Recommended**, **Complete** or **Custom** and choose the components to enable.
4. Start the game and open **Driftkings settings** from the launcher in the hangar footer.

The installer keeps your existing settings when you reinstall. To choose the components again, select **Reset to defaults and choose the components again** on the folder page. The installer backs up your current settings first.

### Option 2 – Manual installation

1. Download the [0.1.11 manual ZIP](https://github.com/dkruben/Driftkings_SettingsLab/releases/download/v0.1.11/Driftkings-0.1.11-WoT-2.4.2.2.zip).
2. Extract its `mods` folder into the game folder and merge it with the existing one.
3. **New installation only** — extract the included `Driftkings-defaults.zip` into the game folder. When updating, skip this step to keep your settings in `mods/configs/driftkings`.
4. Start the game and open **Driftkings settings** from the launcher in the hangar footer.

Check that you have one active copy at `mods/2.4.2.2/driftkings.wotmod`. Keep your personal settings when replacing the package.

### Updating

The updater needs access to GitHub. It verifies the signed manifest, game version, download size and SHA-256. Confirm installation in the settings panel and close the game so the helper can apply the update. Settings remain in `mods/configs/driftkings`.

An older copy may miss an update if its loader cannot recognize your region (for example, SEA) or if a game update has moved the active mods folder. In that case, or if GitHub is unreachable in the game, use a matching download from the [release page](https://github.com/dkruben/Driftkings_SettingsLab/releases). Never change the client region or rename game folders to force an installation.

## Settings, profiles and updates

The settings panel includes profiles, themes, UI scale, translations and update channels. Marker changes can be previewed on a tank before you apply them. Select the **stable** channel for public releases, or **beta** to receive prerelease updates.

Custom images and sounds go in `mods/configs/driftkings/images/` and `mods/configs/driftkings/sixthsense/`. Uninstalling keeps these folders.

### Statistics and regional services

Online player ratings depend on regional statistics services. On CN, Driftkings skips player statistics requests and never redirects those accounts to EU, NA or ASIA services. Other features remain available when a statistics service cannot be reached. Account Manager keeps saved logins associated with their regions.

Expected values for the statistics ratings are refreshed automatically from an HTTPS source, with retries and a last-known-valid local cache kept if a refresh fails. Ratings that use the WNX formula read the local cache only. Driftkings does not fetch WNX data from the internet.

### Anonymous statistics (optional)

Anonymous usage statistics are **off by default**. When you turn them on, the mod sends a random installation ID, the mod and game versions, the region and the error types to Google Analytics. It never sends player names, account details or error messages. Turning the option off stops sending and deletes the installation ID.

### Optional behaviour explained

- **Clan reward collection.** Free reward collection is separate from *Automatic purchases with Tour Coins*. That option is **off by default**. When you turn it on, Driftkings spends Tour of Duty coins (Tour Coins) without a confirmation to unlock the next clan progression stage whenever your balance covers its price. It never spends credits or gold.
- **Remove fog (off by default).** An optional setting in Battle preferences. When you turn it on, Driftkings builds a separate package on your computer from this installation's map data after you close the game, and installs it for the next start. The main Driftkings mod is not changed. Turning the option off, resetting settings to defaults or turning Driftkings off removes the package. Activation requires your explicit action.
- **Account manager.** Account e-mails and passwords are stored only on this computer, in a file protected with the game client's credential protection. This is not a guarantee of encryption. Signing in is still done on the login screen.
- **Anonymous statistics.** Optional and off by default (see above).
- **Updates.** A Windows helper applies a prepared update after the World of Tanks client exits.

## Languages

In-game text is available in 18 languages: Chinese (Simplified and Traditional), Czech, German, English, Spanish, French, Hungarian, Italian, Japanese, Korean, Polish, Portuguese, Russian, Thai, Turkish, Ukrainian and Vietnamese. English is the fallback. The installer has its own language selection. Translation corrections are welcome on [Discord](https://discord.gg/k2Stjv5fS5).

## 0.1.12 Stable candidate

**In development. The latest published version is still 0.1.11.**

- One package now targets compatible EU, NA, ASIA and CN clients. The installer checks the game version and region and recognizes SEA as ASIA.
- Startup checks distinguish the client region from the display language. Unknown clients, RU/Lesta and malformed region settings are rejected. Common Test remains separate.
- The Windows update helper checks the destination again before replacing the mod. Existing settings and profiles are preserved.
- Regional services use consistent account and server identifiers. CN player ratings stay disabled without falling back to another region.
- Updated development dependencies for JavaScript tooling and added regression tests for region detection and update safety.

For World of Tanks 2.4.2.2, we compared EU #1018, NA #1020, ASIA #1017 and CN #1019. All 25 selected interface files matched byte for byte across the four builds (13 Gameface resources, four shared JavaScript chunks and eight Flash movies). This comparison covers those files and builds only. It does not establish in-game behaviour or regional service availability. The development build uses EU #1018 inputs. Installer checks used simulated clients and an inert payload in Windows Sandbox. Live gameplay testing is pending.

## What's new in 0.1.11

[Stable release](https://github.com/dkruben/Driftkings_SettingsLab/releases/tag/v0.1.11) · 26 December 2026

- Updated native Gameface, Scaleform and vehicle marker integration for World of Tanks EU 2.4.2.2 build 1018.
- You can now display client and server reticles together without changing your native server aim preference. Choose from six styles — Chevron, Arc, Needle, Diamond, Corners and Dash.
- Updated the vehicle carousel, crew progression tooltips and BattleInfo integration for the EU client.
- Fixed unsupported disabled-state selectors in the hangar settings launcher.

## What's new in 0.1.10

- Local WNX counts radio and tracking assistance. Stun remains available as a gameplay statistic. The WNX formula, rounding and expected-value cache compatibility are preserved.
- The Tomato.gg palette shows WNX in nine Driftkings bands using Unicum.gg thresholds and existing Tomato.gg colours. The other seven continuous metrics retain their original thresholds and interpolation, with one shared hexadecimal colour sequence in the resource.
- Local WNX recalculates when the assistance policy changes. WN8 calculations and existing configurations are preserved.

## What's new in 0.1.9

- Compatibility with World of Tanks 2.4.2.1, including updated Gameface carousel and battle-results integration.
- Vehicle-marker cleanup for the updated native battle markers.
- Expected-value refresh uses verified HTTPS, with safe cache publication, retry backoff and last-known-valid cache retention.
- WNX reads compatible local caches and handles calculation revisions without an online WNX refresh.
- Production profiles for EU, NA, ASIA and CN. See [historical validation](#historical-validation) for coverage.

## What's new in 0.1.8

- Crew barracks cards show crew progression in one line.
- Battle loading screen layout is stabilised.
- Settings previews and formatted text layout are corrected. Multilingual Gameface fonts are restored.
- Default configurations are simplified. Account Manager, repair controls, zoom and purchases stay off by default.
- Installer validates the game destination before installing.
- CN statistics are not requested from the EU, NA or ASIA services. CN statistics are not provided.

## Support and issues

- Questions and help: [Discord](https://discord.gg/k2Stjv5fS5).
- Bugs and feature requests: open an issue on [GitHub](https://github.com/dkruben/Driftkings_SettingsLab/issues). Include your game version, build number, region, Driftkings version and steps to reproduce the issue. Remove personal data before sharing excerpts from `game.log`.
- Security concerns: see [SECURITY.md](SECURITY.md).

## Fair play

Check the fair play policy for your region. The game operator decides which modifications are permitted. Enable only the options allowed by the current rules. The optional fog-removal setting is off by default and is turned on only by the user.

## Credits and license

Driftkings SettingsLab is released under the **GNU General Public License v3.0**; see [licence](licence). Contributors are listed in the project's commit history. Thank you to the Driftkings community for testing, translations and feedback.

World of Tanks is a trademark of Wargaming.net. This project is not affiliated with or endorsed by Wargaming.net.
