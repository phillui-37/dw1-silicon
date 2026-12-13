#!/usr/bin/env python3
"""Build, verify glibc baseline, smoke-test, and package a portable Linux x86_64 release."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

GLIBC_RE = re.compile(r"\bGLIBC_(\d+(?:\.\d+)+)\b")

DISC_LABELS = {
    "us": ("USA", "Digimon World (USA)"),
    "jp_rev1": ("JP Rev 1", "Digimon World (Japan) (Rev 1)"),
}


def parse_version_tuple(raw: str) -> tuple[int, ...]:
    return tuple(int(part) for part in raw.split("."))


def format_version_tuple(ver: tuple[int, ...]) -> str:
    return ".".join(str(part) for part in ver)


def parse_max_glibc(readelf_output: str) -> tuple[int, ...]:
    """Return the highest GLIBC_* version referenced in `readelf --version-info` output."""
    versions = [parse_version_tuple(m.group(1)) for m in GLIBC_RE.finditer(readelf_output)]
    if not versions:
        raise ValueError("no GLIBC_* symbol versions found in readelf output")
    return max(versions)


def check_glibc_ceiling(found: tuple[int, ...], max_allowed: tuple[int, ...]) -> None:
    if found > max_allowed:
        raise RuntimeError(
            f"binary requires GLIBC_{format_version_tuple(found)}, "
            f"exceeding ceiling GLIBC_{format_version_tuple(max_allowed)}"
        )


def format_runtime_txt(max_glibc: tuple[int, ...], ldd_output: str) -> str:
    ver = format_version_tuple(max_glibc)
    return (
        "Platform: Linux x86_64\n"
        f"Highest required glibc symbol version: GLIBC_{ver}\n"
        f"Minimum glibc requirement: glibc {ver} or newer (built on Ubuntu 22.04 baseline).\n"
        "Graphics: Vulkan-capable driver and X11/Wayland desktop libraries.\n"
        "\n"
        "Dynamic library resolution on the build host:\n"
        f"{ldd_output.rstrip()}\n"
    )


def format_readme_txt(version: str, disc_target: str) -> str:
    short_label, disc_title = DISC_LABELS.get(disc_target, (disc_target, f"Digimon World ({disc_target})"))
    return (
        f"Digimon World native port v{version} - {short_label}\n"
        "\n"
        "Run ./dw1. Requires an x86_64 Linux system with a Vulkan-capable graphics driver "
        "and the runtime libraries listed in RUNTIME.txt.\n"
        "To add an application-menu entry with a Settings action:\n"
        "  python3 tools/install-desktop.py ./dw1\n"
        "The installer records the current executable path; rerun it if you move the package.\n"
        "\n"
        f"Pick your own {disc_title} .cue/.bin disc image when prompted. No game data is included.\n"
        "\n"
        "F1: host settings (volume, display, size, input and control mapping).\n"
        "--settings: open settings before loading a disc.\n"
        "--console: terminal diagnostics when needed.\n"
        "Newer stable releases prompt before opening the download page; no automatic replacement occurs.\n"
        "Saves and settings live in the per-user data directory, outside this package.\n"
        "\n"
        "See README.md, docs/release-check.md, SOURCE.txt and the license files.\n"
    )


def format_source_txt(version: str, tag: str, commit: str, repo: str, disc_target: str) -> str:
    target_desc = {
        "us": "us (USA)",
        "jp_rev1": "jp_rev1 (Japan, Rev 1)",
    }.get(disc_target, disc_target)
    return (
        f"Version: {version}\n"
        f"Tag: {tag}\n"
        f"Commit: {commit}\n"
        f"Repository: https://github.com/{repo}\n"
        f"Disc target: {target_desc}\n"
        "Platform: linux-x86_64\n"
    )


def read_crate_version(repo_root: Path) -> str:
    cargo_toml = (repo_root / "crates/dw1/Cargo.toml").read_text(encoding="utf-8")
    match = re.search(r'^version\s*=\s*"([^"]+)"', cargo_toml, re.MULTILINE)
    if not match:
        raise RuntimeError("could not find version in crates/dw1/Cargo.toml")
    return match.group(1)


def run_checked(cmd: list[str], cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
    proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(
            f"command failed ({proc.returncode}): {' '.join(cmd)}\n"
            f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )
    return proc.stdout


def smoke_test_binary(binary: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="dw1-linux-smoke-") as tmp:
        tmp_path = Path(tmp)
        env = os.environ.copy()
        env["DW1_SAVE_DIR"] = str(tmp_path / "save-dir")
        env["XDG_CONFIG_HOME"] = str(tmp_path / "config")
        env["XDG_DATA_HOME"] = str(tmp_path / "data")
        missing = tmp_path / "missing-card.mcd"
        proc = subprocess.run(
            [str(binary), "import-card", str(missing)],
            capture_output=True,
            text=True,
            timeout=15,
            env=env,
        )
        if proc.returncode != 1 or "missing-card.mcd" not in proc.stderr:
            raise RuntimeError(
                f"smoke test failed (rc={proc.returncode}):\n"
                f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
            )


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def build_and_package(args: argparse.Namespace) -> Path:
    repo_root = Path(args.repo).resolve()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    target_dir = Path(args.target_dir).resolve() if args.target_dir else repo_root / "target"

    version = args.version or read_crate_version(repo_root)
    tag = args.tag or f"v{version}"
    commit = args.commit or run_checked(
        ["git", "-c", "safe.directory=*", "-C", str(repo_root), "rev-parse", "HEAD"]
    ).strip()

    if not args.skip_build:
        build_env = os.environ.copy()
        build_env["DW1_VERSION"] = args.disc_target
        build_env["CARGO_TARGET_DIR"] = str(target_dir)
        subprocess.run(
            ["cargo", "build", "-p", "dw1", "--release", "--locked"],
            cwd=repo_root,
            env=build_env,
            check=True,
        )

    binary = target_dir / "release" / "dw1"
    if not binary.is_file():
        raise FileNotFoundError(f"built binary not found at {binary}")

    readelf_out = run_checked(["readelf", "--version-info", "-W", str(binary)])
    max_glibc = parse_max_glibc(readelf_out)
    check_glibc_ceiling(max_glibc, parse_version_tuple(args.max_glibc))

    ldd_out = run_checked(["ldd", str(binary)])
    if "not found" in ldd_out:
        raise RuntimeError(f"unresolved shared library in ldd output:\n{ldd_out}")

    smoke_test_binary(binary)

    pkg_name = f"dw1-native-linux-x86_64-{args.disc_target}"
    archive_path = out_dir / f"{pkg_name}.tar.gz"

    with tempfile.TemporaryDirectory(prefix="dw1-stage-") as stage_root:
        stage = Path(stage_root) / pkg_name
        (stage / "docs").mkdir(parents=True)
        (stage / "packaging").mkdir(parents=True)
        (stage / "tools").mkdir(parents=True)

        shutil.copy2(binary, stage / "dw1")
        for rel in [
            "LICENSE-APACHE",
            "LICENSE-MIT",
            "README.md",
            "docs/release-check.md",
            "packaging/dw1-silicon.desktop.in",
            "packaging/icon-1024.png",
            "tools/install-desktop.py",
        ]:
            shutil.copy2(repo_root / rel, stage / rel)

        (stage / "README.txt").write_text(
            format_readme_txt(version, args.disc_target), encoding="utf-8"
        )
        (stage / "RUNTIME.txt").write_text(
            format_runtime_txt(max_glibc, ldd_out), encoding="utf-8"
        )
        (stage / "SOURCE.txt").write_text(
            format_source_txt(version, tag, commit, args.repository, args.disc_target),
            encoding="utf-8",
        )

        with tarfile.open(archive_path, "w:gz") as tar:
            tar.add(stage, arcname=pkg_name)

    digest = sha256_file(archive_path)
    print(f"archive={archive_path}")
    print(f"bytes={archive_path.stat().st_size}")
    print(f"sha256={digest}")
    print(f"max_glibc=GLIBC_{format_version_tuple(max_glibc)}")
    return archive_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".", help="Path to dw1-silicon repository root")
    parser.add_argument("--out-dir", required=True, help="Output directory for the release tarball")
    parser.add_argument("--target-dir", default=None, help="Cargo target directory override")
    parser.add_argument("--disc-target", default="jp_rev1", choices=["us", "jp_rev1"])
    parser.add_argument("--max-glibc", default="2.35", help="Maximum allowed GLIBC version (default: 2.35)")
    parser.add_argument("--version", default=None, help="Release version (default: crates/dw1/Cargo.toml)")
    parser.add_argument("--tag", default=None, help="Release tag (default: v<version>)")
    parser.add_argument("--commit", default=None, help="Source commit SHA (default: git HEAD)")
    parser.add_argument("--repository", default="phillui-37/dw1-silicon")
    parser.add_argument("--skip-build", action="store_true", help="Package an already-built binary")
    args = parser.parse_args(argv)
    build_and_package(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
