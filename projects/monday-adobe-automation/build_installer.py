#!/usr/bin/env python3
"""
LUKEZIGGER AI — CROSS-PLATFORM NATIVE INSTALLER & EXECUTABLE BUILDER
Compiles LukeZiggerStudio desktop application into native standalone binaries:
- macOS:   dist_mac/LukeZiggerStudio.app and dist_mac/LukeZiggerStudio-macOS.zip
- Windows: dist_win/LukeZiggerStudio.exe

Zero exposed .py source files in production release.
Supports:
  --dry-check    : Validates all bundle dependencies & entry points without running full C compile.
  --build-local  : Executes Nuitka compilation for the current OS and verifies output artifact.
"""

import os
import sys
import shutil
import zipfile
import platform
import argparse
import subprocess
from pathlib import Path

# Resolve base directories
APP_ROOT = Path(__file__).resolve().parent
WORKSPACE_ROOT = APP_ROOT.parent

ENTRY_SCRIPT = APP_ROOT / "app_launcher.py"
DATA_DIRS = ["config", "data"]
CORE_PACKAGES = ["playwright", "cv2", "pandas", "openpyxl", "tkinter"]


def get_target_platform() -> str:
    """Return 'Darwin', 'Windows', or system name."""
    return platform.system()


def run_dry_check() -> bool:
    """
    Validate all prerequisites, bundle dependencies, directory structures,
    and build flags without waiting for long C compilation.
    """
    print("=" * 80)
    print("       LUKEZIGGER AI — STANDALONE PACKAGING PRE-FLIGHT DRY CHECK       ")
    print("=" * 80)

    host_os = get_target_platform()
    arch = platform.machine()
    print(f"• Host OS:             {host_os} ({platform.platform()})")
    print(f"• CPU Architecture:    {arch}")
    print(f"• Python Executable:   {sys.executable}")
    print(f"• Python Version:      {platform.python_version()}")

    all_passed = True

    # 1. Check entry point
    print("\n[1/4] Checking Entry Point Script...")
    if ENTRY_SCRIPT.exists() and ENTRY_SCRIPT.is_file():
        sz_kb = ENTRY_SCRIPT.stat().st_size / 1024.0
        print(f"  ✓ {ENTRY_SCRIPT.name} found ({sz_kb:.1f} KB)")
    else:
        print(f"  ✗ Missing entry script: {ENTRY_SCRIPT}")
        all_passed = False

    # 2. Check bundled asset directories
    print("\n[2/4] Checking Bundled Assets & Directories...")
    for dname in DATA_DIRS:
        dp = APP_ROOT / dname
        if dp.exists() and dp.is_dir():
            files_count = len(list(dp.rglob("*")))
            print(f"  ✓ {dname}/ directory found ({files_count} items)")
        else:
            print(f"  ✗ Missing directory: {dp}")
            all_passed = False

    # 3. Check core module importability
    print("\n[3/4] Validating Core Dependency Imports...")
    for pkg in CORE_PACKAGES:
        try:
            if pkg == "cv2":
                import cv2
                ver = getattr(cv2, "__version__", "ok")
            elif pkg == "tkinter":
                import tkinter
                ver = "std-lib"
            else:
                mod = __import__(pkg)
                ver = getattr(mod, "__version__", "ok")
            print(f"  ✓ Package '{pkg}': Available (v{ver})")
        except ImportError as e:
            print(f"  ✗ Package '{pkg}': MISSING ({e})")
            all_passed = False

    # 4. Check Nuitka availability
    print("\n[4/4] Validating Nuitka Compiler...")
    try:
        import nuitka.Version
        nuitka_ver = nuitka.Version.getNuitkaVersion()
        print(f"  ✓ Nuitka Compiler: Available (v{nuitka_ver})")
    except Exception:
        try:
            import nuitka
            print("  ✓ Nuitka Compiler: Available")
        except ImportError:
            print("  ✗ Nuitka is not installed in the active environment.")
            all_passed = False

    # Display platform-specific packaging target
    print("\n" + "-" * 80)
    if host_os == "Darwin":
        print("• Target Artifact:     dist_mac/LukeZiggerStudio.app")
        print("• Distribution Bundle: dist_mac/LukeZiggerStudio-macOS.zip")
    elif host_os == "Windows":
        print("• Target Artifact:     dist_win/LukeZiggerStudio.exe")
        print("• Distribution Bundle: Standalone Executable (Windows Onefile)")
    else:
        print(f"• Target Artifact:     dist_{host_os.lower()}/LukeZiggerStudio")
    print("-" * 80)

    if all_passed:
        print("\n>>> PRE-FLIGHT DRY CHECK: ALL 4 CHECKS PASSED SUCCESSFULLY! <<<\n")
    else:
        print("\n>>> PRE-FLIGHT DRY CHECK: ISSUES DETECTED. PLEASE RESOLVE ABOVE ERRORS. <<<\n")

    return all_passed


def get_nuitka_command(host_os: str) -> list[str]:
    """Construct the platform-specific Nuitka compile command."""
    cmd = [
        sys.executable,
        "-m",
        "nuitka",
        "--standalone",
        "--assume-yes-for-downloads",
        "--remove-output",
        "--enable-plugin=tk-inter",
    ]

    # Data directories
    for dname in DATA_DIRS:
        dp = APP_ROOT / dname
        if dp.exists():
            cmd.append(f"--include-data-dir={dp}={dname}")

    # Core packages to embed
    for pkg in ["playwright", "cv2", "pandas", "openpyxl", "tkinter"]:
        cmd.append(f"--include-package={pkg}")

    cmd.append("--include-package=src.network")

    if host_os == "Darwin":
        out_dir = APP_ROOT / "dist_mac"
        cmd.extend([
            "--macos-create-app-bundle",
            "--macos-app-name=LukeZiggerStudio",
            f"--output-dir={out_dir}",
            str(ENTRY_SCRIPT)
        ])
    elif host_os == "Windows":
        out_dir = APP_ROOT / "dist_win"
        cmd.extend([
            "--onefile",
            "--windows-console-mode=disable",
            "--output-filename=LukeZiggerStudio.exe",
            f"--output-dir={out_dir}",
            str(ENTRY_SCRIPT)
        ])
    else:
        out_dir = APP_ROOT / f"dist_{host_os.lower()}"
        cmd.extend([
            f"--output-dir={out_dir}",
            str(ENTRY_SCRIPT)
        ])

    return cmd


def get_pyinstaller_command(host_os: str) -> list[str]:
    """Construct platform-specific PyInstaller compile command."""
    sep = ";" if host_os == "Windows" else ":"
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--windowed",
        "--name=LukeZiggerStudio",
        f"--paths={APP_ROOT}",
        "--collect-submodules=src",
        "--collect-submodules=scripts",
    ]

    for dname in DATA_DIRS:
        dp = APP_ROOT / dname
        if dp.exists():
            cmd.append(f"--add-data={dp}{sep}{dname}")

    extra_assets = [
        ("src/browser/template_photo_reference.png", "src/browser"),
        ("src/workflow/ui_map.json", "src/workflow"),
    ]
    for rel_src, rel_dst in extra_assets:
        asset_file = APP_ROOT / rel_src
        if asset_file.exists():
            cmd.append(f"--add-data={asset_file}{sep}{rel_dst}")

    for pkg in CORE_PACKAGES + ["src.network", "playwright.sync_api", "PIL._tkinter_finder"]:
        cmd.append(f"--hidden-import={pkg}")

    if host_os == "Darwin":
        cmd.extend([
            f"--distpath={APP_ROOT / 'dist_mac'}",
            f"--workpath={APP_ROOT / 'build_mac'}",
            str(ENTRY_SCRIPT)
        ])
    elif host_os == "Windows":
        cmd.extend([
            "--onefile",
            f"--distpath={APP_ROOT / 'dist_win'}",
            f"--workpath={APP_ROOT / 'build_win'}",
            str(ENTRY_SCRIPT)
        ])
    return cmd


def create_windows_buildkit() -> Path:
    """Package a clean Windows BuildKit zip for distribution to Windows workstations."""
    out_dir = APP_ROOT / "dist_win_source"
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = out_dir / "LukeZiggerStudio-Windows-BuildKit.zip"
    if zip_path.exists():
        zip_path.unlink()

    print("=" * 80)
    print("       CREATING CLEAN WINDOWS WORKSTATION BUILD-KIT ARCHIVE       ")
    print("=" * 80)

    EXCLUDED_DIRS = {
        "profiles", "evidence", "dist_mac", "build_mac", "dist_win", "build_win",
        "dist_win_source", ".venv_mac", ".pytest_cache", "logs", "pilot_evidence",
        "reports", "__pycache__"
    }
    EXCLUDED_EXTS = {".pyc", ".pyo", ".pyd", ".spec", ".log"}
    EXCLUDED_FILES = {"v2_coordinator.db-shm", "v2_coordinator.db-wal", "live_monitor.html"}

    included_count = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for item in APP_ROOT.rglob("*"):
            if item.is_dir():
                continue

            rel = item.relative_to(APP_ROOT)
            parts = rel.parts

            if any(p in EXCLUDED_DIRS for p in parts):
                continue
            if item.suffix in EXCLUDED_EXTS:
                continue
            if item.name in EXCLUDED_FILES:
                continue

            # Ensure coordinator.drain inside zip is strictly '1\n'
            if item.name == "coordinator.drain":
                zf.writestr(str(rel), "1\n")
                included_count += 1
                continue

            # Clean app_config.json inside zip (clear machine-specific locked board)
            if item.name == "app_config.json" and parts[0] == "config":
                try:
                    cfg = json.loads(item.read_text(encoding="utf-8"))
                    cfg["locked_board_url"] = ""
                    cfg["locked_board_id"] = ""
                    cfg["locked_board_title"] = ""
                    zf.writestr(str(rel), json.dumps(cfg, indent=2))
                    included_count += 1
                    continue
                except Exception:
                    pass

            zf.write(item, str(rel))
            included_count += 1

    size_mb = zip_path.stat().st_size / (1024.0 * 1024.0)
    print(f"✓ Successfully built Windows BuildKit: {zip_path} ({size_mb:.2f} MB, {included_count} files)")
    return zip_path


def build_local(engine: str = "pyinstaller"):
    """Execute local compilation and produce distribution artifacts."""
    host_os = get_target_platform()
    print("=" * 80)
    print(f"       STARTING LOCAL NATIVE COMPILATION FOR [{host_os.upper()}] via [{engine.upper()}]       ")
    print("=" * 80)

    if not run_dry_check():
        print("[BUILD ERROR] Pre-flight dry check failed. Aborting build.")
        sys.exit(1)

    if engine == "nuitka":
        cmd = get_nuitka_command(host_os)
    else:
        cmd = get_pyinstaller_command(host_os)

    print(f"\n[BUILD] Executing {engine} command:\n{' '.join(cmd)}\n")

    res = subprocess.run(cmd, cwd=str(APP_ROOT))
    if res.returncode != 0:
        print(f"\n[BUILD ERROR] Compilation failed with exit code {res.returncode}.")
        sys.exit(res.returncode)

    print("\n[BUILD] Compilation finished successfully. Verifying output...")

    if host_os == "Darwin":
        app_path = APP_ROOT / "dist_mac" / "LukeZiggerStudio.app"
        zip_path = APP_ROOT / "dist_mac" / "LukeZiggerStudio-macOS.zip"

        if not app_path.exists():
            print(f"[ERROR] Expected .app bundle not found at {app_path}")
            sys.exit(1)

        # 1. Compile bytecode and purge exposed project .py source files from bundle
        print("Purging exposed project .py source files from application bundle...")
        subprocess.run([sys.executable, "-m", "compileall", "-b", str(app_path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        py_deleted = 0
        for py_file in list(app_path.rglob("*.py")):
            if "cv2" in py_file.parts and py_file.name in ["config.py", "config-3.py", "load_config_py3.py"]:
                continue
            py_file.unlink()
            py_deleted += 1
        print(f"✓ Verified 0 exposed project .py files (purged {py_deleted} source files, pure binary/bytecode bundle).")

        # Code sign and remove extended attributes
        print("Applying ad-hoc code signature and clearing extended attributes...")
        subprocess.run(["xattr", "-cr", str(app_path)], check=False)
        subprocess.run(["codesign", "--force", "--deep", "--sign", "-", str(app_path)], check=False)

        # Verify architecture
        bin_path = app_path / "Contents" / "MacOS" / "LukeZiggerStudio"
        if bin_path.exists():
            lipo_res = subprocess.run(["lipo", "-archs", str(bin_path)], capture_output=True, text=True)
            print(f"✓ Binary architecture: {lipo_res.stdout.strip()}")

        print(f"✓ Created macOS App Bundle: {app_path}")

        # Create distribution zip archive
        print(f"Creating distribution archive: {zip_path.name}...")
        if zip_path.exists():
            zip_path.unlink()
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for file_p in app_path.rglob("*"):
                arcname = file_p.relative_to(app_path.parent)
                zf.write(file_p, arcname)

        zip_size_mb = zip_path.stat().st_size / (1024.0 * 1024.0)
        print(f"✓ Created Distribution Zip: {zip_path} ({zip_size_mb:.2f} MB)")

    elif host_os == "Windows":
        exe_path = APP_ROOT / "dist_win" / "LukeZiggerStudio.exe"
        if not exe_path.exists() or exe_path.stat().st_size == 0:
            print(f"[ERROR] Expected Windows executable not found at {exe_path}")
            sys.exit(1)

        exe_size_mb = exe_path.stat().st_size / (1024.0 * 1024.0)
        print(f"✓ Created Windows Standalone Executable: {exe_path} ({exe_size_mb:.2f} MB)")

    print("\n================================================================================")
    print("  STANDALONE COMPILATION COMPLETE — ZERO EXPOSED .PY SOURCE FILES IN RELEASE   ")
    print("================================================================================\n")


def main():
    parser = argparse.ArgumentParser(description="LukeZigger AI Standalone Cross-Platform Builder")
    parser.add_argument("--dry-check", action="store_true", help="Perform pre-flight dry check without building")
    parser.add_argument("--build-local", action="store_true", help="Run local compilation")
    parser.add_argument("--engine", choices=["pyinstaller", "nuitka"], default="pyinstaller", help="Packaging engine (pyinstaller or nuitka)")
    parser.add_argument("--client-bundle", action="store_true", help="Package universal client bundle with auto free proxy pool and direct IP fallback")
    parser.add_argument("--build-win-kit", action="store_true", help="Generate LukeZiggerStudio-Windows-BuildKit.zip for Windows workstations")

    args = parser.parse_args()

    if args.build_win_kit:
        create_windows_buildkit()
        sys.exit(0)
    elif args.dry_check:
        passed = run_dry_check()
        sys.exit(0 if passed else 1)
    elif args.build_local:
        if args.client_bundle:
            print("\n[CLIENT BUNDLE] Universal Client Package flag active: Auto Indian Proxy Fetcher & Direct-IP Fallback embedded.")
        build_local(engine=args.engine)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
