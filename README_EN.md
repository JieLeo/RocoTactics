# RocoTactics

[简体中文](README.md) | **English**

A lightweight, transparent always-on-top **PvP** HUD assistant for *Roco Kingdom: World* (*洛克王国：世界*), designed for 6v6 player-vs-player battles, built with pure Python + PyQt5 and a bundled one-click local Pak data updater.

## Features

- **Transparent Always-on-Top HUD**: Draggable, 4-edge resizable, collapsible, adjustable opacity and font size, with global hotkeys `F8` (show/hide) and `F9` (click-through toggle).
- **Real-Time PvP Battle Sync**: Passively parses local game traffic (read-only) to track 6v6 teams, HP, energy (including dynamic max energy), weather, in-battle temporary levels (including levels above 60), switches/replacements, revives, in-battle evolutions, and 3-tier Buff lifecycles (temporary buffs cleared on switch, persistent pet buffs cleared only on KO such as Freeze, and field/area marks inherited on switch).
- **Deterministic Damage, Extra/DoT Settlement & Joint Nature/Stat Narrowing**: Float32 deterministic damage engine with arbitrary-level stat formulas (automatically rescaling on in-battle level changes) showing damage ranges, type effectiveness, and KO verdicts for your 4 skills. Counter-attacking moves display **dual normal & counter damage**; automatically computes **Starfall mark detonation, Reconstruct bonus damage**, and **end-of-round Poison/Burn/Leech/Heal settlement & Electric burst warnings** (with combined-settlement KO indicators). Jointly narrows opponent natures (31 natures × 0–60 discrete IVs) and stat ranges from valid observed HP, damage (including 50%–90% fixed-reduction counter/defense skills), and turn order (safely skipping 100% reduction, endure-at-1HP clamps, misses, passive/counter/indirect hits, and unmodeled buffs). Opponent skill slots display only regular active moves actually cast in the current match, leaving uncast slots blank.
- **One-Click Local Pak Data Update**: Open `≡` → **Update Data** and enter your local `Win64\NRC\Content\Paks` folder (or game install root / Android `.apk`) to incrementally extract and update pets, skills, buffs, and protocol schemas in seconds—no waiting for a new release.

## Quick Start

### Option 1: Portable Release (Recommended, No Installation Needed)

1. Download the latest `RocoTactics-win64-v*.zip` from the **Releases** page and extract it anywhere (fully portable, zero registry writes—simply delete the folder to uninstall).
2. Launchers included:
   - `启动_管理员抓包.bat`: Requests Administrator privileges and starts live packet capture (requires [Npcap](https://npcap.com/); launch before starting the game).
   - `启动_演示模式.bat`: Offline 6v6 demo battle (no game client required).
   - `RocoTactics.exe`: Opens the HUD directly (manual calculation or one-click data update via the `≡` menu).
   - `一键更新数据.bat` / `RocoTacticsUpdater.exe`: One-click local game data updater.

For a player-friendly UI walkthrough, see [操作指南.md](操作指南.md) (Chinese).

### Option 2: Run from Source

- Python 3.12+, install dependencies:
  ```bash
  pip install -r requirements.txt
  ```
- Run & test:
  ```powershell
  run.bat --demo            # 6v6 demo replay
  run.bat --auto-capture    # Live capture (Administrator + Npcap required)
  update.bat --status       # Inspect local database & unpacker status
  pytest tests -v           # Run unit tests (set QT_QPA_PLATFORM=offscreen for headless)
  ```

### Building the Portable Release

```powershell
# First publish tools/nrc_unpack_src/ to tools/NrcUnpack.exe (requires .NET 10 SDK & CUE4Parse rocom branch)
pip install pyinstaller
python scripts/build_release.py --version 1.1.3
```
Outputs are generated under `release/RocoTactics/` and `release/RocoTactics-win64-v1.1.3.zip`.

## Credits & References

- Unpacking pipeline inspired by [rocom-parse](https://github.com/whoisnian/rocom-parse) and [CUE4Parse](https://github.com/whoisnian/CUE4Parse) (`rocom` branch).
- Protocol parsing core based on [Roco-Kingdom-Protocol-Parser](https://github.com/yuzeis/Roco-Kingdom-Protocol-Parser).

## Disclaimer

1. **Educational & Research Use Only**: This is a personal open-source project intended solely for learning network protocol analysis, desktop UI development, and battle math simulation. **Commercial use or any violation of the game's Terms of Service is strictly prohibited.**
2. **Passive Read-Only Local Analysis**: This tool only performs passive local packet inspection and client-side calculation. **It does NOT inject into the game process, read/write game memory, modify game client files, intercept/alter network packets, or provide any automation/botting features.**
3. **Use at Your Own Risk**: Users assume all risks and responsibilities associated with using this software (including any potential account risks). The author provides this project "as is" without warranty of any kind and is not liable for any direct or indirect damages.
4. **Intellectual Property**: *Roco Kingdom: World* (*洛克王国：世界*) and all related trademarks, names, game data, and assets belong to their respective copyright holders (Tencent / Morefun Studios). This repository does not distribute the game client or copyrighted art/audio assets. Please contact the author for removal if any infringement is believed to exist.
