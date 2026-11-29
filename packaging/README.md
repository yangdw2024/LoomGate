# LoomGate Package Manager Manifests

Zero-friction distribution manifests for **LoomGate v2.0.0** across macOS and Windows.

## One-Command Install

### macOS (Homebrew Cask — Apple Silicon)

```bash
brew install --cask ./packaging/homebrew/loomgate.rb
```

*(Once published to a tap such as `yangdw2024/tap`:)*

```bash
brew install --cask yangdw2024/tap/loomgate
```

### Windows (Scoop)

```powershell
scoop install ./packaging/scoop/loomgate.json
```

*(Once added to a Scoop bucket:)*

```powershell
scoop bucket add loomgate https://github.com/yangdw2024/LoomGate
scoop install loomgate/loomgate
```

### Windows (WinGet)

```powershell
winget install --manifest ./packaging/winget/yangdw2024.LoomGate.yaml
```

*(Once merged into `microsoft/winget-pkgs`:)*

```powershell
winget install --id yangdw2024.LoomGate -e
```

## Release Asset URLs (v2.0.0)

- **macOS (Apple Silicon DMG)**: `https://github.com/yangdw2024/LoomGate/releases/download/v2.0.0/LoomGate_2.0.0_aarch64.dmg`
- **Windows (NSIS Setup EXE)**: `https://github.com/yangdw2024/LoomGate/releases/download/v2.0.0/LoomGate_2.0.0_x64-setup.exe`
- **Windows (MSI Installer)**: `https://github.com/yangdw2024/LoomGate/releases/download/v2.0.0/LoomGate_2.0.0_x64_en-US.msi`

## Updating SHA-256 Checksums After Publishing a Release

1. Compute SHA-256 hashes of the uploaded GitHub Release artifacts:

   **macOS / Linux:**
   ```bash
   shasum -a 256 LoomGate_2.0.0_aarch64.dmg LoomGate_2.0.0_x64-setup.exe LoomGate_2.0.0_x64_en-US.msi
   ```

   **Windows (PowerShell):**
   ```powershell
   Get-FileHash LoomGate_2.0.0_x64-setup.exe, LoomGate_2.0.0_x64_en-US.msi -Algorithm SHA256
   ```

2. Replace the placeholder hashes in:
   - `packaging/homebrew/loomgate.rb` -> `sha256 "<64-char-hex>"`
   - `packaging/scoop/loomgate.json` -> `architecture.64bit.hash`
   - `packaging/winget/yangdw2024.LoomGate.yaml` -> `Installers[0].InstallerSha256` (uppercase hex)
