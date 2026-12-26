# Driftkings SettingsLab

**A customizable interface modpack for World of Tanks**: battle statistics, hangar enhancements, aiming tools, vehicle markers and one integrated settings panel.

[![Latest release](https://img.shields.io/github/v/release/dkruben/Driftkings_SettingsLab?label=Latest%20release)](https://github.com/dkruben/Driftkings_SettingsLab/releases/latest)
[![0.1.11 Stable](https://img.shields.io/badge/0.1.11-Stable-brightgreen)](https://github.com/dkruben/Driftkings_SettingsLab/releases/tag/v0.1.11)
[![World of Tanks EU 2.4.2.2 build 1018](https://img.shields.io/badge/WoT_EU-2.4.2.2_%231018-red)](docs/releases/0.1.11-validation.md)
[![Discord](https://img.shields.io/badge/Discord-Community-5865F2)](https://discord.gg/k2Stjv5fS5)
[![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0-green)](licence)

---

## Download

The latest published release is **[Driftkings 0.1.11 Stable](https://github.com/dkruben/Driftkings_SettingsLab/releases/tag/v0.1.11)** for **World of Tanks EU SD 2.4.2.2 #1018**.

| Download | When to use it |
| --- | --- |
| [Windows installer](https://github.com/dkruben/Driftkings_SettingsLab/releases/download/v0.1.11/Driftkings-0.1.11-WoT-2.4.2.2-Setup.exe) | Recommended for a fresh installation or an update. |
| [Manual ZIP](https://github.com/dkruben/Driftkings_SettingsLab/releases/download/v0.1.11/Driftkings-0.1.11-WoT-2.4.2.2.zip) | Install the WOTMOD yourself. The archive includes the default settings for new installations. |
| [WOTMOD only](https://github.com/dkruben/Driftkings_SettingsLab/releases/download/v0.1.11/driftkings.wotmod) | Replace the mod file if you already have your settings. |

[SHA-256 checksums](https://github.com/dkruben/Driftkings_SettingsLab/releases/download/v0.1.11/SHA256SUMS.txt) · [Detached signature](https://github.com/dkruben/Driftkings_SettingsLab/releases/download/v0.1.11/SHA256SUMS.txt.sig) · [All releases](https://github.com/dkruben/Driftkings_SettingsLab/releases)

## What it offers

Enable only the components you want. Each one can be configured from a single settings panel, with profiles and live previews.

- **Battle** – custom player panels and team statistics, vehicle markers, performance ratings (WN8, EFF, WNX, XTE, XTDB and others), Marks of Excellence and High Caliber progress, vehicle health, minimap enhancements, spotted and assist notifications, Sixth Sense alerts and a battle log.
- **Aiming & camera** – third-person and sniper camera options, gun traverse limits, aiming reticles and countdown, shell flight time, armour-penetration indicator, artillery blast radius, server turret synchronization, autoaim target highlight and repair shortcuts.
- **Hangar** – vehicle carousel with statistics, crew progression, Marks of Excellence in the hangar and tech tree, service-record ratings, hangar preferences, an editable hangar clock and an account manager.
- **Utilities** – a footer launcher that opens the settings panel from the hangar, an optional clan-reward collector, a sound-bank loader and an optional, off-by-default fog-removal option (see below).

Ratings and progress figures are estimates. They do not predict battle results, awards or gun-mark progress. Vehicle-marker customization applies to regular battle modes; special modes keep the native markers.

## Compatibility

Driftkings is a standalone package: it needs no other mod and includes its own interface layer.

| Area | Status |
| --- | --- |
| 0.1.11 Stable | **EU SD 2.4.2.2 #1018 only.** NA, ASIA and CN are outside the scope of this release. |
| EU validation | Automated checks and the isolated update from 0.1.10 passed. The owner waived in-game testing of the signed package. [Validation record](docs/releases/0.1.11-validation.md) |
| Game version (0.1.10, historical) | [World of Tanks 2.4.2.1](docs/releases/0.1.10-validation.md) |
| Game version (0.1.9, historical) | World of Tanks **2.4.2.1** |
| Game version (0.1.8, historical) | World of Tanks **2.4.2.0** |
| Production regions for 0.1.9 | **EU, NA, ASIA and CN**, subject to the verification status below |
| Other regions | Not supported |

### Historical verification for 0.1.9

| Region | Client build | Status |
| --- | --- | --- |
| EU | 2.4.2.1 #1011 | Installed-client identity and native inputs verified. Gameplay validation pending. |
| NA | 2.4.2.1 #1012 | Installed-client identity and native inputs verified. Exercised gameplay scope accepted by the owner. |
| ASIA | 2.4.2.1 #1014 | Source-level compatibility only. No installed-client or gameplay validation. |
| CN | 2.4.2.1 #1013 | Source-level compatibility only. No installed-client or gameplay validation. |

A matching game version alone does not guarantee that a region is validated for a given Driftkings release. Please report problems on [Discord](https://discord.gg/k2Stjv5fS5) or [GitHub](https://github.com/dkruben/Driftkings_SettingsLab/issues).

## Installation

Close World of Tanks before you install or update. Check your client version against the release notes. Do not move an older WOTMOD into a newer game version folder.

### Option 1 – Windows installer (recommended)

1. Download and run the [0.1.11 Windows installer](https://github.com/dkruben/Driftkings_SettingsLab/releases/download/v0.1.11/Driftkings-0.1.11-WoT-2.4.2.2-Setup.exe).
2. Choose your language and confirm the game folder (the one that contains `version.xml`).
3. Pick **Recommended**, **Complete** or **Custom** and choose the components to enable.
4. Start the game and open **Driftkings settings** from the launcher in the hangar footer.

The installer keeps your existing settings when you reinstall. To choose the components again, select **Reset to defaults and choose the components again** on the folder page; your current settings are backed up first.

### Option 2 – Manual installation

1. Download the [0.1.11 manual ZIP](https://github.com/dkruben/Driftkings_SettingsLab/releases/download/v0.1.11/Driftkings-0.1.11-WoT-2.4.2.2.zip).
2. Extract its `mods` folder into the game folder and merge it with the existing one.
3. **New installation only** — extract the included `Driftkings-defaults.zip` into the game folder. When updating, skip this step to keep your settings in `mods/configs/driftkings`.
4. Start the game and open **Driftkings settings** from the launcher in the hangar footer.

The package is installed to `mods/2.4.2.2/driftkings.wotmod`. Make sure the folder matches your game version.

### Updating

The in-game updater downloads the signed update, checks its signature, size and SHA-256 before applying it, and applies it after the game has closed. Your settings under `mods/configs/driftkings` are kept.

## Settings, profiles and updates

The settings panel includes profiles, themes, UI scale, translations and update channels. Marker changes can be previewed on a tank before you apply them. Select the **stable** channel for public releases, or **beta** to receive prerelease updates.

Custom images and sounds go in `mods/configs/driftkings/images/` and `mods/configs/driftkings/sixthsense/`. Uninstalling keeps these folders.

### Statistics data

Expected values for the statistics ratings are refreshed automatically from an HTTPS source, with retries and a last-known-valid local cache kept if a refresh fails. Ratings that use the WNX formula read the local cache only: Driftkings does not fetch WNX data from the internet.

### Anonymous statistics (optional)

Anonymous usage statistics are **off by default**. When you turn them on, the mod sends a random installation ID, the mod and game versions, the region and the error types to Google Analytics. It never sends player names, account details or error messages. Turning the option off stops sending and deletes the installation ID.

### Optional behaviour explained

- **Clan reward collection.** Free reward collection is separate from *Automatic purchases with Tour Coins*. That option is **off by default**. When you turn it on, Driftkings spends Tour of Duty coins (Tour Coins) without a confirmation to unlock the next clan progression stage whenever your balance covers its price. It never spends credits or gold.
- **Remove fog (off by default).** An optional setting in Battle preferences. When you turn it on, Driftkings builds a separate package on your computer from this installation's map data after you close the game, and installs it for the next start. The main Driftkings mod is not changed. Turning the option off, resetting settings to defaults or turning Driftkings off removes the package. Activation requires your explicit action.
- **Account manager.** Account e-mails and passwords are stored only on this computer, in a file protected with the game client's credential protection. This is not a guarantee of encryption. Signing in is still done on the login screen.
- **Anonymous statistics.** Optional and off by default (see above).
- **Updates.** A Windows helper applies a prepared update after the World of Tanks client exits.

## Languages

In-game text is available in 18 languages: Chinese (Simplified and Traditional), Czech, German, English, Spanish, French, Hungarian, Italian, Japanese, Korean, Polish, Portuguese, Russian, Thai, Turkish, Ukrainian and Vietnamese. English is the fallback. Translation corrections are welcome on [Discord](https://discord.gg/k2Stjv5fS5).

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
- Production profiles for EU, NA, ASIA and CN, with the verification status shown above.

## What's new in 0.1.8

- Crew barracks cards show crew progression in one line.
- Battle loading screen layout is stabilised.
- Settings previews and formatted text layout are corrected. Multilingual Gameface fonts are restored.
- Default configurations are simplified. Account Manager, repair controls, zoom and purchases stay off by default.
- Installer validates the game destination before installing.
- CN statistics are not requested from the EU, NA or ASIA services. CN statistics are not provided.

## Support and issues

- Questions and help: [Discord](https://discord.gg/k2Stjv5fS5).
- Bugs and feature requests: open an issue on [GitHub](https://github.com/dkruben/Driftkings_SettingsLab/issues). Include your game version, region, the Driftkings version and, if possible, the relevant lines from `game.log`.
- Security concerns: see [SECURITY.md](SECURITY.md).

## Fair play

Driftkings is an interface modpack. Wargaming decides what is permitted in World of Tanks. Check the current rules and terms before you use any mod, and keep the options you enable within them. The optional fog-removal setting is off by default and is turned on only by the user.

## Credits and license

Driftkings SettingsLab is released under the **GNU General Public License v3.0**; see [licence](licence). Contributors are listed in the project's commit history. Thanks to the Driftkings community for testing and feedback.

World of Tanks is a trademark of Wargaming.net. This project is not affiliated with or endorsed by Wargaming.net.
