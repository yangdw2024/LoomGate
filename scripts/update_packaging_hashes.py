#!/usr/bin/env python3
"""Update LoomGate packaging manifests (Homebrew, Scoop, WinGet) with verified release SHA-256 checksums.

Examples:
  python scripts/update_packaging_hashes.py --version 2.1.0 --checksums SHA256SUMS.txt
  python scripts/update_packaging_hashes.py --release-json release.json
  python scripts/update_packaging_hashes.py --version 2.1.0 --github-repo yangdw2024/LoomGate
  python scripts/update_packaging_hashes.py --version 2.0.0 \
      --dmg-sha256 60c442a4... --exe-sha256 e0b59d57... --msi-sha256 c09f4ba1...
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path
from typing import Dict, Optional

SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
CHECKSUM_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+[* ]?(.+?)\s*$")


def validate_sha256(value: str, label: str) -> str:
    cleaned = value.strip()
    if cleaned.startswith("sha256:"):
        cleaned = cleaned[len("sha256:") :]
    if not SHA256_RE.match(cleaned):
        raise ValueError(f"Invalid SHA-256 digest for {label}: {value!r}")
    return cleaned.lower()


def parse_checksums_text(text: str) -> Dict[str, str]:
    hashes: Dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = CHECKSUM_LINE_RE.match(line)
        if match:
            digest, filename = match.group(1).lower(), Path(match.group(2).strip()).name
            hashes[filename] = digest
    return hashes


def parse_release_json(data: dict) -> tuple[Optional[str], Dict[str, str]]:
    tag = str(data.get("tag_name") or "").strip()
    version = tag[1:] if tag.startswith("v") else (tag or None)
    hashes: Dict[str, str] = {}
    for asset in data.get("assets", []):
        name = str(asset.get("name") or "").strip()
        digest = asset.get("digest")
        if name and isinstance(digest, str) and digest:
            try:
                hashes[name] = validate_sha256(digest, name)
            except ValueError:
                pass
    return version, hashes


def fetch_github_release(repo: str, tag: str) -> dict:
    normalized_tag = tag if tag.startswith("v") else f"v{tag}"
    url = f"https://api.github.com/repos/{repo}/releases/tags/{normalized_tag}"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "LoomGate-Packaging-Updater/1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def find_asset_hash(hashes: Dict[str, str], suffix: str) -> Optional[str]:
    for name, digest in hashes.items():
        if name.endswith(suffix):
            return digest
    return None


def update_homebrew(path: Path, version: str, dmg_sha: str, dry_run: bool) -> str:
    content = path.read_text(encoding="utf-8")
    updated = re.sub(r'(?m)^(\s*version\s+)"[^"]+"', rf'\1"{version}"', content)
    updated = re.sub(
        r'(?m)^(\s*sha256\s+)(?::no_check(?:\s+#.*)?|"[^"]+")',
        rf'\1"{dmg_sha}"',
        updated,
    )
    updated = re.sub(
        r'(?m)^(\s*url\s+")[^"]+(")',
        rf'\1https://github.com/yangdw2024/LoomGate/releases/download/v{version}/LoomGate_{version}_aarch64.dmg\2',
        updated,
    )
    if not dry_run:
        path.write_text(updated, encoding="utf-8", newline="\n")
    return updated


def update_scoop(path: Path, version: str, exe_sha: str, dry_run: bool) -> str:
    data = json.loads(path.read_text(encoding="utf-8"))
    exe_name = f"LoomGate_{version}_x64-setup.exe"
    data["version"] = version
    arch = data.setdefault("architecture", {}).setdefault("64bit", {})
    arch["url"] = f"https://github.com/yangdw2024/LoomGate/releases/download/v{version}/{exe_name}"
    arch["hash"] = exe_sha
    installer = data.get("installer")
    if isinstance(installer, dict) and isinstance(installer.get("script"), list):
        installer["script"] = [
            re.sub(r'LoomGate_[^\\/"\s]+_x64-setup\.exe', exe_name, line)
            for line in installer["script"]
        ]
    rendered = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    if not dry_run:
        path.write_text(rendered, encoding="utf-8", newline="\n")
    return rendered


def update_winget(path: Path, version: str, msi_sha: str, dry_run: bool) -> str:
    content = path.read_text(encoding="utf-8")
    msi_url = f"https://github.com/yangdw2024/LoomGate/releases/download/v{version}/LoomGate_{version}_x64_en-US.msi"
    updated = re.sub(r"(?m)^PackageVersion:\s*.+$", f"PackageVersion: {version}", content)
    updated = re.sub(r"(?m)^(\s*InstallerUrl:\s*).+$", rf"\g<1>{msi_url}", updated)
    updated = re.sub(r"(?m)^(\s*InstallerSha256:\s*).+$", rf"\g<1>{msi_sha.upper()}", updated)
    if not dry_run:
        path.write_text(updated, encoding="utf-8", newline="\n")
    return updated


def main() -> int:
    parser = argparse.ArgumentParser(description="Update LoomGate Homebrew, Scoop, and WinGet SHA-256 manifests.")
    parser.add_argument("--version", help="Release semver without leading 'v', e.g. 2.1.0")
    parser.add_argument("--checksums", type=Path, help="Path to SHA256SUMS.txt / shasum output")
    parser.add_argument("--release-json", type=Path, help="Path to GitHub Release API JSON file")
    parser.add_argument("--github-repo", help="Fetch release metadata from GitHub API, e.g. yangdw2024/LoomGate")
    parser.add_argument("--tag", help="GitHub tag to query (defaults to v<version>)")
    parser.add_argument("--dmg-sha256", help="SHA-256 for LoomGate_<version>_aarch64.dmg")
    parser.add_argument("--exe-sha256", help="SHA-256 for LoomGate_<version>_x64-setup.exe")
    parser.add_argument("--msi-sha256", help="SHA-256 for LoomGate_<version>_x64_en-US.msi")
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--dry-run", action="store_true", help="Validate and print summary without writing files")
    args = parser.parse_args()

    hashes: Dict[str, str] = {}
    inferred_version: Optional[str] = None

    if args.release_json:
        inferred_version, release_hashes = parse_release_json(json.loads(args.release_json.read_text(encoding="utf-8")))
        hashes.update(release_hashes)

    if args.github_repo:
        tag = args.tag or (f"v{args.version}" if args.version else "")
        if not tag:
            parser.error("--github-repo requires --tag or --version")
        inferred_version, release_hashes = parse_release_json(fetch_github_release(args.github_repo, tag))
        hashes.update(release_hashes)

    if args.checksums:
        hashes.update(parse_checksums_text(args.checksums.read_text(encoding="utf-8")))

    version = (args.version or inferred_version or "").lstrip("v")
    if not version:
        parser.error("Release version is required (pass --version or --release-json with tag_name)")

    dmg_sha = validate_sha256(args.dmg_sha256, "dmg") if args.dmg_sha256 else find_asset_hash(hashes, "_aarch64.dmg")
    exe_sha = validate_sha256(args.exe_sha256, "exe") if args.exe_sha256 else find_asset_hash(hashes, "_x64-setup.exe")
    msi_sha = validate_sha256(args.msi_sha256, "msi") if args.msi_sha256 else find_asset_hash(hashes, "_x64_en-US.msi")

    missing = [name for name, val in (("dmg", dmg_sha), ("exe", exe_sha), ("msi", msi_sha)) if not val]
    if missing:
        raise SystemExit(f"Missing SHA-256 digest(s) for: {', '.join(missing)}")

    assert dmg_sha and exe_sha and msi_sha

    hb_path = args.repo_root / "packaging" / "homebrew" / "loomgate.rb"
    scoop_path = args.repo_root / "packaging" / "scoop" / "loomgate.json"
    winget_path = args.repo_root / "packaging" / "winget" / "yangdw2024.LoomGate.yaml"

    update_homebrew(hb_path, version, dmg_sha, args.dry_run)
    update_scoop(scoop_path, version, exe_sha, args.dry_run)
    update_winget(winget_path, version, msi_sha, args.dry_run)

    mode = "DRY-RUN" if args.dry_run else "UPDATED"
    print(f"[{mode}] LoomGate v{version} packaging manifests:")
    print(f"  - {hb_path}: sha256={dmg_sha}")
    print(f"  - {scoop_path}: hash={exe_sha}")
    print(f"  - {winget_path}: InstallerSha256={msi_sha.upper()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
