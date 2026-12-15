#!/usr/bin/env python3
"""
Interactive setup for the TACC HPC MCP Server for Bioinformatics.
Run once per cluster — writes ~/.tacc_mcp.json and patches ~/.ssh/config.
Running it again adds another cluster (or updates one) and keeps the rest.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

CONFIG_PATH = Path.home() / ".tacc_mcp.json"
SSH_CONFIG  = Path.home() / ".ssh" / "config"

BANNER = """
╔══════════════════════════════════════════════════════════╗
║     TACC HPC MCP Server — Setup                         ║
╚══════════════════════════════════════════════════════════╝
This wizard will:
  1. Ask for your HPC cluster connection details
  2. Add a ControlMaster SSH alias to ~/.ssh/config
  3. Write ~/.tacc_mcp.json (read by server.py at runtime)
  4. Print the Claude Code registration command to run

Works with TACC Lonestar6, Frontera, Stampede, or any
SLURM-based HPC cluster accessible via SSH.

Press Ctrl+C to abort at any time.
"""


def ask(prompt: str, default: str = "") -> str:
    if default:
        val = input(f"  {prompt} [{default}]: ").strip()
        return val or default
    while True:
        val = input(f"  {prompt}: ").strip()
        if val:
            return val
        print("    (required — please enter a value)")


def patch_ssh_config(alias: str, hostname: str, user: str) -> None:
    """Add a ControlMaster Host block to ~/.ssh/config if not already present."""
    SSH_CONFIG.parent.mkdir(mode=0o700, exist_ok=True)
    SSH_CONFIG.touch(mode=0o600, exist_ok=True)

    existing = SSH_CONFIG.read_text()

    if re.search(rf"^Host\s+{re.escape(alias)}\s*$", existing, re.MULTILINE):
        print(f"  ~/.ssh/config already has a 'Host {alias}' block — skipping.")
        return

    block = (
        f"\nHost {alias}\n"
        f"    HostName {hostname}\n"
        f"    User {user}\n"
        f"    ControlMaster auto\n"
        f"    ControlPath ~/.ssh/cm_%r@%h:%p\n"
        f"    ControlPersist 4h\n"
    )
    with open(SSH_CONFIG, "a") as f:
        f.write(block)
    print(f"  Added 'Host {alias}' block to ~/.ssh/config")


def test_connection(alias: str) -> bool:
    """Try a BatchMode SSH ping to see if ControlMaster is already active."""
    try:
        r = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=4",
             alias, "echo OK"],
            capture_output=True, text=True, timeout=8
        )
        return r.returncode == 0 and "OK" in r.stdout
    except Exception:
        return False


def find_venv_python(repo_dir: Path) -> str | None:
    """Return path to python inside the repo's .venv, if it exists."""
    venv_py = repo_dir / ".venv" / "bin" / "python"
    return str(venv_py) if venv_py.exists() else None


def find_uv() -> str | None:
    candidates = [
        Path.home() / ".local" / "bin" / "uv",
        Path("/usr/local/bin/uv"),
        Path("/opt/homebrew/bin/uv"),
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    result = subprocess.run(["which", "uv"], capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else None


KNOWN_HOSTS = {
    "ls6":       "ls6.tacc.utexas.edu",
    "frontera":  "frontera.tacc.utexas.edu",
    "stampede3": "stampede3.tacc.utexas.edu",
    "vista":     "vista.tacc.utexas.edu",
}


def load_config() -> dict:
    """Load the existing config; a flat single-cluster config becomes one system."""
    empty = {"default_system": "", "systems": {}}
    if not CONFIG_PATH.exists():
        return empty
    try:
        cfg = json.loads(CONFIG_PATH.read_text())
    except Exception:
        return empty
    if isinstance(cfg.get("systems"), dict):
        cfg.setdefault("default_system", "")
        return cfg
    if cfg.get("hpc_host") or cfg.get("tacc_host"):
        print("  Existing single-cluster config found — keeping it as system 'default'.")
        return {"default_system": "default", "systems": {"default": cfg}}
    return empty


def main() -> None:
    print(BANNER)

    cfg = load_config()
    systems = cfg["systems"]
    if systems:
        print(f"Clusters already in {CONFIG_PATH}: {', '.join(systems)}")
        print("This run ADDS or UPDATES one cluster — the others are kept.")
        print()

    # ── Gather info ──────────────────────────────────────────────────────
    print("Step 1 — HPC cluster connection details")
    print()
    sys_name = ask("Short name for this cluster (e.g. ls6, frontera)",
                   "ls6" if "ls6" not in systems else "frontera")
    hostname = ask("HPC hostname", KNOWN_HOSTS.get(sys_name, "ls6.tacc.utexas.edu"))
    prev_user = next((s.get("hpc_user") or s.get("tacc_user") for s in systems.values()
                      if s.get("hpc_user") or s.get("tacc_user")), "")
    user     = ask("Your HPC username", prev_user)
    alias    = ask("SSH alias (short name for this cluster)",
                   "tacc" if not systems else sys_name)

    print()
    print("Step 2 — Project location on the HPC cluster")
    print("  (The root directory of your analysis project on the cluster,")
    print("   e.g. /work/12345/jsmith/my-rnaseq-project)")
    print()
    project_dir = ask("Absolute path to project on HPC")
    logs_subdir = ask("Subfolder for pipeline run logs (relative to project)", "logs/runs")
    account     = ask("SLURM allocation for sbatch --account (blank = your default)", " ").strip()

    # ── Write SSH config ─────────────────────────────────────────────────
    print()
    print("Step 3 — Patching ~/.ssh/config")
    patch_ssh_config(alias, hostname, user)

    # ── Write ~/.tacc_mcp.json ───────────────────────────────────────────
    systems[sys_name] = {
        "hpc_host":    alias,
        "hpc_user":    user,
        "project_dir": project_dir,
        "logs_subdir": logs_subdir,
    }
    if account:
        systems[sys_name]["account"] = account
    if cfg["default_system"] not in systems:
        cfg["default_system"] = sys_name
    elif cfg["default_system"] != sys_name:
        if ask(f"Make '{sys_name}' the default cluster? (y/n)", "n").lower().startswith("y"):
            cfg["default_system"] = sys_name
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2) + "\n")
    print()
    print(f"  Config written to {CONFIG_PATH}")
    print(f"  Clusters: {', '.join(systems)}  (default: {cfg['default_system']})")

    # ── Set up Python environment ────────────────────────────────────────
    print()
    print("Step 4 — Setting up Python environment")
    repo_dir = Path(__file__).parent.resolve()

    # Prefer existing .venv in the repo
    venv_py = find_venv_python(repo_dir)
    if venv_py:
        print(f"  Using existing .venv: {venv_py}")
        python_cmd = venv_py
    else:
        uv_path = find_uv()
        if not uv_path:
            print("  uv not found — installing it now...")
            subprocess.run(
                "curl -LsSf https://astral.sh/uv/install.sh | sh",
                shell=True, check=True
            )
            uv_path = str(Path.home() / ".local" / "bin" / "uv")
        print(f"  uv found at: {uv_path}")

        print("  Creating .venv with Python 3.12...")
        subprocess.run(
            [uv_path, "venv", str(repo_dir / ".venv"), "--python", "3.12"],
            check=True
        )
        print("  Installing mcp package...")
        subprocess.run(
            [uv_path, "pip", "install", "--python", str(repo_dir / ".venv" / "bin" / "python"),
             "mcp"],
            check=True
        )
        venv_py = str(repo_dir / ".venv" / "bin" / "python")
        python_cmd = venv_py
        print(f"  Environment ready: {python_cmd}")

    # Verify mcp is importable
    result = subprocess.run(
        [python_cmd, "-c", "from mcp.server.fastmcp import FastMCP; print('  mcp OK')"],
        capture_output=True, text=True
    )
    if result.returncode != 0:
        print(f"  WARNING: mcp import failed: {result.stderr.strip()}")
        print(f"  Try manually:  {python_cmd} -m pip install mcp")
    else:
        print(result.stdout.strip())

    # ── Print Claude Code registration command ───────────────────────────
    server_py = str(repo_dir / "server.py")
    print()
    print("─" * 62)
    print("Step 5 — Register with Claude Code")
    print()
    print("  Run this command from your analysis project directory:")
    print()
    print(f"    cd /path/to/your/analysis-project")
    print(f"    claude mcp add tacc-hpc \\")
    print(f"      {python_cmd} \\")
    print(f"      {server_py}")
    print()
    print("  Then verify:")
    print("    claude mcp list")
    print("─" * 62)

    # ── Test SSH ─────────────────────────────────────────────────────────
    print()
    print("Step 6 — Testing SSH connection")
    if test_connection(alias):
        print(f"  SSH is live (ControlMaster already active).")
    else:
        print(f"  No active session found.")
        print(f"  Open one with:  ssh {alias}")
        print(f"  (Enter your password + MFA token — only needed once per 4 hours)")

    print()
    print("Setup complete!")
    print()
    print("Daily usage:")
    print(f"  1. Open an HPC session:  ssh {alias}")
    print( "  2. Open Claude Code in your project directory")
    print( "  3. The tacc-hpc MCP tools are now available in Claude")
    print()
    print("Quick test in Claude:")
    print("  Call get_started() to verify everything is working.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nAborted.")
        sys.exit(1)
