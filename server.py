#!/usr/bin/env python3
"""
TACC HPC MCP Server for Bioinformatics
Connects Claude Code to any SLURM HPC cluster (TACC Lonestar6, Frontera, etc.)
via SSH ControlMaster.

Configuration is read from ~/.tacc_mcp.json (written by setup.py).
Required fields:
  hpc_host     — SSH alias from ~/.ssh/config  (e.g. "tacc")
  hpc_user     — your HPC username             (e.g. "jsmith")
  project_dir  — absolute path to your project on the cluster
                 (e.g. "/work/12345/jsmith/my-project")

Optional fields:
  logs_subdir  — subfolder under project_dir for run logs  (default: "logs/runs")
  account      — SLURM allocation passed to sbatch --account (default: none,
                 SLURM then uses your default allocation)

Several clusters in one config (optional):
  {
    "default_system": "ls6",
    "systems": {
      "ls6":      {"hpc_host": "tacc",     "hpc_user": "jsmith",
                   "project_dir": "/work/12345/jsmith/my-project"},
      "frontera": {"hpc_host": "frontera", "hpc_user": "jsmith",
                   "project_dir": "/work2/12345/jsmith/frontera/my-project"}
    }
  }
Every tool accepts an optional `system` argument ("ls6", "frontera", ...).
When omitted, `default_system` is used. The flat single-cluster format above
is still accepted and is treated as one system named "default".

First time? Call:  get_started()
"""

import subprocess
import json
import textwrap
from contextvars import ContextVar
from pathlib import Path
from mcp.server.fastmcp import FastMCP

# ── Config — loaded lazily so the server never crashes at startup ───────────

CONFIG_PATH = Path.home() / ".tacc_mcp.json"
_CFG: dict | None = None


def _cfg() -> dict | None:
    global _CFG
    if _CFG is not None:
        return _CFG
    if not CONFIG_PATH.exists():
        return None
    try:
        with open(CONFIG_PATH) as f:
            _CFG = json.load(f)
        return _CFG
    except Exception:
        return None


# The system (cluster) the current tool call is addressed to. Set by
# _require_cfg() at the top of every tool, read by the helpers below.
_ACTIVE: ContextVar[dict | None] = ContextVar("active_system", default=None)


def _systems() -> dict:
    """Return {system_name: system_config}. A flat config is one system, "default"."""
    cfg = _cfg()
    if not cfg:
        return {}
    if isinstance(cfg.get("systems"), dict) and cfg["systems"]:
        return cfg["systems"]
    if cfg.get("hpc_host") or cfg.get("tacc_host"):
        return {"default": cfg}
    return {}


def _default_system() -> str:
    systems = _systems()
    if not systems:
        return ""
    name = (_cfg() or {}).get("default_system", "")
    return name if name in systems else next(iter(systems))


def _require_cfg(system: str = "") -> tuple[dict | None, str]:
    """
    Resolve `system` (empty = default system) and make it the active one.
    Returns (system_config, error_message). error_message is empty on success.
    """
    _ACTIVE.set(None)
    if _cfg() is None:
        return None, (
            "No config found at ~/.tacc_mcp.json.\n"
            "Run setup once:  python3 /path/to/tacc-mcp-bio/setup.py\n"
            "Or call get_started() for a step-by-step guide."
        )
    systems = _systems()
    if not systems:
        return None, f"No cluster is defined in {CONFIG_PATH}. Run setup.py."
    name = (system or "").strip() or _default_system()
    if name not in systems:
        return None, (
            f"Unknown system '{name}'. Available systems: {', '.join(systems)} "
            f"(default: {_default_system()})."
        )
    sc = dict(systems[name])
    # Accept both old key names (tacc_host/tacc_user) and new generic ones
    host_key = "hpc_host" if "hpc_host" in sc else "tacc_host"
    user_key = "hpc_user" if "hpc_user" in sc else "tacc_user"
    for key in (host_key, user_key, "project_dir"):
        if not sc.get(key):
            where = f"system '{name}'" if "systems" in (_cfg() or {}) else "Config"
            return None, f"{where} is missing required key '{key}' in {CONFIG_PATH}."
    sc["name"] = name
    _ACTIVE.set(sc)
    return sc, ""


def _active() -> dict | None:
    """The system the current tool call resolved, else the default system."""
    return _ACTIVE.get() or _require_cfg()[0]


def _host() -> str:
    sc = _active()
    if not sc:
        return ""
    return sc.get("hpc_host") or sc.get("tacc_host", "")

def _user() -> str:
    sc = _active()
    if not sc:
        return ""
    return sc.get("hpc_user") or sc.get("tacc_user", "")

def _project() -> str:
    sc = _active()
    return sc["project_dir"].rstrip("/") if sc else ""

def _logs_dir() -> str:
    sc = _active()
    if not sc:
        return ""
    sub = sc.get("logs_subdir", "logs/runs")
    return f"{_project()}/{sub}"


mcp = FastMCP("tacc-hpc")


# ── SSH helper ──────────────────────────────────────────────────────────────

_SSH_HINT = (
    "SSH ControlMaster is not active.\n"
    "Fix: open a terminal and run:  ssh {host}\n"
    "You only need to authenticate once — the connection stays open for 4 hours."
)


def _ssh(cmd: str, timeout: int = 60) -> dict:
    """Run a shell command on the HPC cluster via ControlMaster SSH."""
    host = _host()
    if not host:
        return {"stdout": "", "stderr": "No HPC host configured.", "returncode": -1, "ok": False}
    try:
        result = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", host, cmd],
            capture_output=True, text=True, timeout=timeout,
        )
        return {
            "stdout":     result.stdout,
            "stderr":     result.stderr,
            "returncode": result.returncode,
            "ok":         result.returncode == 0,
        }
    except subprocess.TimeoutExpired:
        return {
            "stdout": "",
            "stderr": _SSH_HINT.format(host=host),
            "returncode": -1, "ok": False,
        }
    except Exception as e:
        return {"stdout": "", "stderr": str(e), "returncode": -1, "ok": False}


def _fmt(r: dict, fallback: str = "(no output)") -> str:
    out = r["stdout"].strip()
    err = r["stderr"].strip()
    if r["ok"]:
        return out or fallback
    hint = _SSH_HINT.format(host=_host()) if "BatchMode" in err or "Permission denied" in err else ""
    msg = f"ERROR (exit {r['returncode']}): {err or out}"
    return f"{msg}\n\n{hint}".strip()


# ══════════════════════════════════════════════════════════════════════════════
# SECTION 1 — GETTING STARTED
# ══════════════════════════════════════════════════════════════════════════════

@mcp.tool()
def get_started() -> str:
    """
    Interactive tutorial for first-time users of the TACC HPC MCP server.

    Explains what this MCP server does, how to configure it, how to open the
    required SSH session, and gives a quick tour of all available tools.
    Call this if you are new to the server or something is not working.
    """
    cfg, err = _require_cfg()
    config_status = "✓  Config found" if cfg else f"✗  Config missing ({CONFIG_PATH})"
    ssh_ok = _ssh("echo OK").get("ok", False) if cfg else False
    host_alias = _host() or "<alias>"
    default_name = _default_system()
    systems_status = ", ".join(
        f"{n} (default)" if n == default_name else n for n in _systems()
    ) or "none configured"
    ssh_status = "✓  SSH ControlMaster is live" if ssh_ok else f"✗  SSH not connected — run: ssh {host_alias}"

    return textwrap.dedent(f"""
    ╔══════════════════════════════════════════════════════════════════╗
    ║       TACC HPC MCP Server — Getting Started Guide               ║
    ╚══════════════════════════════════════════════════════════════════╝

    This MCP server lets Claude Code talk to your HPC cluster directly —
    check jobs, read logs, browse files, run analyses, submit new jobs —
    without you having to open a terminal and SSH in yourself.

    ── CURRENT STATUS ──────────────────────────────────────────────────
      {config_status}
      {ssh_status}
      Systems: {systems_status}

    ── STEP 1: ONE-TIME SETUP (if config is missing) ───────────────────
      Run the interactive wizard in your terminal:

        python3 /path/to/tacc-mcp-bio/setup.py

      It will ask for:
        • HPC hostname  (e.g. ls6.tacc.utexas.edu)
        • Your HPC username
        • A short SSH alias (e.g. "tacc")
        • Your project path on the cluster (e.g. /work/12345/user/project)

      Then it writes ~/.tacc_mcp.json and patches ~/.ssh/config.

    ── STEP 2: OPEN AN SSH SESSION EACH DAY ────────────────────────────
      Before using any tool, authenticate once:

        ssh {host_alias}     ← enter password + MFA token if required

      The ControlMaster keeps it alive for 4 hours automatically.
      You only need to do this once per session, not before every command.

    ── STEP 3: VERIFY IT WORKS ─────────────────────────────────────────
      Call:  check_connection()
      Expected output:  "Connected to HPC: ..."

    ── TOOL QUICK REFERENCE ────────────────────────────────────────────

      CONNECTION & STATUS
        check_connection()         — verify SSH is live
        get_started()              — this guide

      SLURM JOBS
        job_status()               — current queue (pending + running)
        job_history(days=3)        — recently completed/failed jobs
        job_details(job_id)        — full info for one job
        cancel_jobs("id1 id2")     — scancel jobs by ID

      PIPELINE
        pipeline_status()          — cross-ref manifest with live queue
        list_runs()                — show all pipeline run timestamps
        run_pipeline(script)       — submit a run_all.sh or step script
        check_outputs(path)        — verify expected output files/dirs exist

      FILES & LOGS
        list_dir(path)             — ls -lh any remote directory
        read_file(path)            — read any remote file (head/tail options)
        read_log(step)             — tail a log from the latest pipeline run
        list_logs()                — list log files for a run
        grep_file(pattern, path)   — search a remote file

      SYSTEM
        disk_usage()               — quota + filesystem usage
        node_load()                — login node CPU/memory snapshot
        git_status()               — git status on HPC
        git_pull()                 — pull latest code on HPC
        run_command(cmd)           — run any shell command (escape hatch)

      ANALYSIS CO-PILOT
        fetch_file(path)           — copy a file from HPC to local Mac
        fetch_results(remote_dir)  — batch-fetch result files from HPC
        submit_analysis(script)    — write + submit a SLURM job
        run_remote_script(script)  — run a short script on the login node
        gwas_top_hits(file)        — extract top GWAS hits inline

    ── MORE THAN ONE CLUSTER ───────────────────────────────────────────
      Run setup.py once per cluster; each run adds a system to the config.
      Every tool takes an optional system argument:

        job_status(system="frontera")
        check_connection(system="ls6")

      Without it, the default system is used. Each cluster needs its own
      SSH session (ssh <its alias>).

    ── COMMON WORKFLOWS ────────────────────────────────────────────────

      "Are my jobs running?"
        → job_status()

      "What happened to job X?"
        → job_history(days=3)   then   job_details("job_id")

      "Did my pipeline finish? Are output files there?"
        → check_outputs("/work/.../results/")

      "I pushed new code — update the cluster"
        → git_pull()

      "Something broke — show me the error"
        → read_log(step="<step_name>", tail_lines=200)

    ── TROUBLESHOOTING ─────────────────────────────────────────────────
      Tools return "SSH ControlMaster is not active"
        →  ssh {host_alias}        (open a new terminal, authenticate)

      Tools not appearing in Claude Code at all
        →  Restart Claude Code — MCP servers are loaded at startup.

      "No config found"
        →  python3 /path/to/tacc-mcp-bio/setup.py
    """).strip()


# ══════════════════════════════════════════════════════════════════════════════
# SECTION 2 — CONNECTION
# ══════════════════════════════════════════════════════════════════════════════

@mcp.tool()
def check_connection(system: str = "") -> str:
    """
    Check whether the SSH ControlMaster session to the HPC cluster is alive.
    Also shows hostname, username, and current system load.
    If not connected, prints the exact command needed to open a session.
        system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    r = _ssh("echo OK && hostname && whoami && uptime")
    if r["ok"]:
        return f"Connected to HPC ({cfg['name']} via {_host()}):\n{r['stdout'].strip()}"
    return (
        f"Not connected to HPC ({cfg['name']}).\n\n"
        f"Open a session with:  ssh {_host()}\n"
        f"(Enter your password + MFA token if required — stays open 4 hours)\n\n"
        f"SSH error: {r['stderr'].strip()}"
    )


# ══════════════════════════════════════════════════════════════════════════════
# SECTION 3 — SLURM JOB MANAGEMENT
# ══════════════════════════════════════════════════════════════════════════════

@mcp.tool()
def job_status(system: str = "") -> str:
    """
    Show all SLURM jobs currently in the queue for this user
    (pending and running), with state, elapsed time, and wait reason.
        system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    r = _ssh(
        f"squeue -u {_user()} "
        "--format='%.10i %.32j %.8T %.10M %.9l %R' "
        "--sort=-V 2>&1"
    )
    output = r["stdout"].strip()
    if not r["ok"]:
        return _fmt(r)
    lines = output.splitlines()
    if len(lines) <= 1:
        return f"No jobs currently in queue for {_user()}."
    return output


@mcp.tool()
def job_history(days: int = 3, system: str = "") -> str:
    """
    Show recently completed, failed, or cancelled SLURM jobs.
    days: how many days back to search (default 3).
    Useful for diagnosing what happened to a job that is no longer in the queue.
        system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    from datetime import datetime, timedelta
    since = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    r = _ssh(
        f"sacct -u {_user()} --starttime={since} "
        "--format='JobID%12,JobName%30,State%12,ExitCode,Start,End,Elapsed' "
        "--noheader 2>&1 | grep -v '\\.batch' | grep -v '\\.extern'"
    )
    if not r["ok"]:
        return _fmt(r)
    out = r["stdout"].strip()
    if not out:
        return f"No completed jobs in the last {days} day(s)."
    header = f"{'JobID':>12}  {'JobName':<30}  {'State':<12}  {'ExitCode':<8}  {'Start':<20}  {'End':<20}  Elapsed"
    return f"{header}\n{'-'*120}\n{out}"


@mcp.tool()
def job_details(job_id: str, system: str = "") -> str:
    """
    Show full SLURM details for a specific job ID.
    Includes working directory, script path, stdout/stderr paths, resource usage.
    Useful for tracking down log files for a specific job.
    job_id: numeric SLURM job ID (e.g. "3210174")
        system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    r = _ssh(
        f"sacct -j {job_id} "
        "--format='JobID,JobName,State,ExitCode,Submit,Start,End,Elapsed,"
        "AllocCPUS,ReqMem,MaxRSS,WorkDir' --parsable2 2>&1"
    )
    return _fmt(r)


@mcp.tool()
def cancel_jobs(job_ids: str, system: str = "") -> str:
    """
    Cancel one or more SLURM jobs by ID.
    job_ids: space-separated list of job IDs, e.g. "3210158 3210159 3210160".
    Array jobs can be cancelled with their base ID, e.g. "3210160" cancels all 3210160_*.
        system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    ids = job_ids.strip()
    if not ids:
        return "No job IDs provided."
    r = _ssh(f"scancel {ids} 2>&1 && echo 'Cancelled: {ids}'")
    return _fmt(r, f"Cancelled: {ids}")


# ══════════════════════════════════════════════════════════════════════════════
# SECTION 4 — PIPELINE MANAGEMENT
# ══════════════════════════════════════════════════════════════════════════════

@mcp.tool()
def pipeline_status(run_id: str = "", system: str = "") -> str:
    """
    Show the status of a pipeline run by cross-referencing the manifest.tsv
    (written at submission) with the live SLURM queue and sacct history.
    run_id: timestamp folder name (e.g. "20260606_080012"). Defaults to most recent run.

    manifest.tsv format (tab-separated, written by your pipeline's submission script):
      step\\tscript\\tjob_id
        system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    logs_dir = _logs_dir()

    if not run_id:
        find_r = _ssh(f"ls -t {logs_dir}/ 2>/dev/null | head -1")
        if not find_r["ok"] or not find_r["stdout"].strip():
            return f"No pipeline runs found in {logs_dir}/"
        run_id = find_r["stdout"].strip()

    run_dir = f"{logs_dir}/{run_id}"

    manifest_r = _ssh(f"cat {run_dir}/manifest.tsv 2>/dev/null")
    queue_r    = _ssh(
        f"squeue -u {_user()} --format='%.10i %.8T %.10M' --noheader 2>/dev/null"
    )
    sacct_r = _ssh(
        f"sacct -u {_user()} --starttime=$(date -d '7 days ago' +%Y-%m-%d 2>/dev/null || date -v-7d +%Y-%m-%d) "
        "--format='JobID,State' --noheader --parsable2 2>/dev/null"
    )

    active: dict[str, tuple[str, str]] = {}
    for line in queue_r["stdout"].splitlines():
        parts = line.split()
        if len(parts) >= 2:
            active[parts[0].strip()] = (parts[1].strip(), parts[2].strip() if len(parts) > 2 else "")

    finished: dict[str, str] = {}
    for line in sacct_r["stdout"].splitlines():
        parts = line.split("|")
        if len(parts) >= 2 and "." not in parts[0]:
            finished[parts[0].strip()] = parts[1].strip()

    lines = [f"Run ID : {run_id}", f"Log dir: {run_dir}", ""]

    if not manifest_r["ok"] or not manifest_r["stdout"].strip():
        lines.append("manifest.tsv not found — jobs may still be initialising.")
        return "\n".join(lines)

    lines.append(f"{'Step':<38} {'Job ID':<14} Status")
    lines.append("-" * 76)

    for row in manifest_r["stdout"].splitlines():
        if row.startswith("step"):
            continue
        parts = row.split("\t")
        if len(parts) < 3:
            continue
        step, _script, jid = parts[0], parts[1], parts[2]
        base_jid = jid.split("_")[0]
        if jid in active or base_jid in active:
            state, elap = active.get(jid) or active.get(base_jid, ("RUNNING", ""))
            status = f"{state}  (elapsed {elap})" if elap else state
        elif jid in finished or base_jid in finished:
            status = finished.get(jid) or finished.get(base_jid, "COMPLETED")
        else:
            status = "not in queue / completed"
        lines.append(f"{step:<38} {jid:<14} {status}")

    return "\n".join(lines)


@mcp.tool()
def list_runs(system: str = "") -> str:
    """
    List all pipeline run directories in the logs folder, newest first.
    Shows the run ID (timestamp), file count, and a summary line from run_all.log.
        system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    logs_dir = _logs_dir()
    r = _ssh(
        f"ls -t {logs_dir}/ 2>/dev/null | head -20 | "
        f"while read d; do "
        f"  nf=$(ls {logs_dir}/$d/ 2>/dev/null | wc -l | tr -d ' '); "
        f"  summary=$(grep -m1 'Submitted\\|ERROR\\|complete\\|DONE' {logs_dir}/$d/run_all.log 2>/dev/null | tail -1 | cut -c1-60); "
        f"  echo \"$d  ($nf files)  $summary\"; "
        f"done"
    )
    if not r["ok"] or not r["stdout"].strip():
        return f"No runs found in {logs_dir}/"
    return f"Pipeline runs in {logs_dir}/\n\n{r['stdout'].strip()}"


@mcp.tool()
def run_pipeline(script: str = "run_all.sh", args: str = "", system: str = "") -> str:
    """
    Submit a pipeline script on the HPC as a background nohup job.
    script: path relative to project_dir, or absolute path. Defaults to run_all.sh.
    args:   extra arguments passed to the script (e.g. "--step 3 --samples samples.txt").
    Returns the nohup log path and the process ID so you can track it.
        system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    proj = _project()
    script_path = script if script.startswith("/") else f"{proj}/{script}"

    r = _ssh(
        f"cd {proj} && "
        f"ts=$(date +%Y%m%d_%H%M%S) && "
        f"log={proj}/logs/nohup_pipeline_$ts.log && "
        f"mkdir -p {proj}/logs && "
        f"nohup bash {script_path} {args} > $log 2>&1 & "
        f"echo \"PID=$! LOG=$log\""
    )
    return _fmt(r)


@mcp.tool()
def check_outputs(
    path: str = "",
    pattern: str = "",
    paths: str = "",
    system: str = "",
) -> str:
    """
    Check whether expected output files or directories exist on the HPC cluster.
    Reports file size and modification time for each path found.

    path:    a single directory or file path to check (absolute path on HPC)
    pattern: glob pattern to match within 'path' (e.g. "*.vcf.gz", "*.bam")
             If path is given without pattern, checks the path itself exists.
    paths:   newline- or comma-separated list of absolute paths to check individually.
             Use this to verify multiple specific output files at once.

    Examples:
      check_outputs(path="/work/.../results/")
      check_outputs(path="/work/.../results/", pattern="*.vcf.gz")
      check_outputs(paths="/work/.../results/sample1.bam, /work/.../results/sample1.bai")
        system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    proj = _project()
    target = path.strip() or proj

    if paths:
        # Check a list of specific paths
        path_list = [p.strip() for p in paths.replace("\n", ",").split(",") if p.strip()]
        checks = " ".join(
            f"if [ -e '{p}' ]; then echo \"✓  $(ls -lhd '{p}' | awk '{{print $5, $6, $7, $8, $9}}')\"; "
            f"else echo \"✗  MISSING: {p}\"; fi;"
            for p in path_list
        )
        r = _ssh(checks, timeout=30)
        out = r["stdout"].strip() or r["stderr"].strip()
        return f"Output check ({len(path_list)} paths)\n{'─'*70}\n{out}"

    elif pattern:
        # List files matching pattern under path
        r = _ssh(f"find {target} -maxdepth 3 -name '{pattern}' -exec ls -lh {{}} \\; 2>&1 | head -100")
        out = _fmt(r, f"No files matching '{pattern}' found under {target}")
        return f"Files matching '{pattern}' under {target}:\n{'─'*70}\n{out}"

    else:
        # Just check if the path exists and list its contents
        r = _ssh(
            f"if [ -e '{target}' ]; then "
            f"  echo \"✓  Exists: $(ls -lhd '{target}' | awk '{{print $5, $6, $7, $8, $9}}')\"; "
            f"  echo ''; "
            f"  ls -lhp '{target}' 2>&1 | head -50; "
            f"else echo \"✗  MISSING: {target}\"; fi"
        )
        return _fmt(r)


# ══════════════════════════════════════════════════════════════════════════════
# SECTION 5 — FILES & LOGS
# ══════════════════════════════════════════════════════════════════════════════

@mcp.tool()
def list_dir(path: str = "", system: str = "") -> str:
    """
    List the contents of a directory on the HPC cluster (ls -lh).
    path: absolute path on HPC. Defaults to the project root.
    Useful for browsing results, data, or any remote directory.
        system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    target = path.strip() or _project()
    r = _ssh(f"ls -lhp {target} 2>&1 | head -100")
    return _fmt(r)


@mcp.tool()
def read_file(
    path: str,
    head_lines: int = 0,
    tail_lines: int = 0,
    max_lines: int = 200,
    system: str = "",
) -> str:
    """
    Read a file on the HPC cluster. Works for any text file — logs, TSVs, scripts, configs.

    path:       absolute path on HPC
    head_lines: show first N lines only (0 = disabled)
    tail_lines: show last N lines only (0 = disabled)
    max_lines:  cap output at this many lines when using neither head nor tail (default 200)

    Examples:
      read_file("/work/.../results/multiqc_report.txt")
      read_file("/work/.../logs/align.log", tail_lines=50)
      read_file("/work/.../scripts/run_all.sh", head_lines=80)
        system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    if head_lines > 0:
        cmd = f"head -{head_lines} {path} 2>&1"
    elif tail_lines > 0:
        cmd = f"tail -{tail_lines} {path} 2>&1"
    else:
        cmd = f"head -{max_lines} {path} 2>&1 && wc -l {path} 2>/dev/null | awk '{{print \"\\n[total: \"$1\" lines]\"}}"
    r = _ssh(cmd, timeout=30)
    if not r["ok"]:
        return f"Could not read {path}:\n{r['stderr']}"
    return f"=== {path} ===\n{r['stdout'] or '(empty)'}"


@mcp.tool()
def list_logs(run_id: str = "", system: str = "") -> str:
    """
    List log files for a pipeline run, sorted by modification time.
    run_id: timestamp folder name. Defaults to the most recent run.
        system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    logs_dir = _logs_dir()
    if not run_id:
        find_r = _ssh(f"ls -t {logs_dir}/ 2>/dev/null | head -1")
        if not find_r["ok"] or not find_r["stdout"].strip():
            return f"No runs found in {logs_dir}/"
        run_id = find_r["stdout"].strip()

    run_dir = f"{logs_dir}/{run_id}"
    r = _ssh(f"ls -lht {run_dir}/ 2>&1 | head -80")
    return f"Run: {run_id}\nDir: {run_dir}\n\n{_fmt(r)}"


@mcp.tool()
def read_log(
    step: str = "",
    path: str = "",
    run_id: str = "",
    tail_lines: int = 100,
    stream: str = "both",
    system: str = "",
) -> str:
    """
    Read (tail) a SLURM log file from the HPC cluster.

    step:       name prefix to match (e.g. "align", "variant_call", "qc")
    path:       full HPC path — overrides step/run_id lookup
    run_id:     timestamp folder name. Defaults to most recent run.
    tail_lines: lines from the end to return (default 100)
    stream:     "out" (stdout only), "err" (stderr only), "both" (default)

    Examples:
      read_log(step="align")
      read_log(step="variant_call", stream="err")
      read_log(path="/work/.../logs/runs/20260606_080012/qc_3210178_1.out")
        system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    logs_dir = _logs_dir()

    if not path:
        if not run_id:
            find_r = _ssh(f"ls -t {logs_dir}/ 2>/dev/null | head -1")
            if not find_r["ok"] or not find_r["stdout"].strip():
                return "No runs found."
            run_id = find_r["stdout"].strip()

        run_dir = f"{logs_dir}/{run_id}"

        if not step:
            return "Provide 'step' (name prefix) or 'path' (full HPC path)."

        if stream == "err":
            glob = f"{step}*.err"
        elif stream == "out":
            glob = f"{step}*.out"
        else:
            glob = f"{step}*"

        find_r = _ssh(f"ls -t {run_dir}/{glob} 2>/dev/null | head -5")
        if not find_r["ok"] or not find_r["stdout"].strip():
            return f"No log files matching '{step}*' in {run_dir}"

        files = find_r["stdout"].strip().splitlines()
        if len(files) == 1:
            path = files[0]
        else:
            parts = []
            for f in files[:5]:
                r2 = _ssh(f"echo '=== {f} ===' && tail -{tail_lines} {f} 2>&1")
                parts.append(r2["stdout"])
            return "\n".join(parts)

    r = _ssh(f"tail -{tail_lines} {path} 2>&1")
    if not r["ok"]:
        return f"Could not read {path}:\n{r['stderr']}"
    return f"=== {path} (last {tail_lines} lines) ===\n{r['stdout'] or '(empty)'}"


@mcp.tool()
def grep_file(pattern: str, path: str, context_lines: int = 2, system: str = "") -> str:
    """
    Search for a pattern in a remote file on the HPC cluster (grep).
    pattern:       grep regex pattern (e.g. "ERROR", "COMPLETED", "Warning")
    path:          absolute path on HPC, or a glob (e.g. "/work/.../logs/*.err")
    context_lines: lines of context before/after each match (default 2)

    Examples:
      grep_file("ERROR", "/work/.../logs/runs/20260606/align*.err")
      grep_file("Pass", "/work/.../results/qc/multiqc_data/multiqc_general_stats.txt")
      grep_file("FAIL", "/work/.../logs/*.err")
        system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    r = _ssh(f"grep -n -C {context_lines} '{pattern}' {path} 2>&1 | head -200", timeout=30)
    out = r["stdout"].strip()
    if not out:
        return f"No matches for '{pattern}' in {path}"
    return f"Matches for '{pattern}' in {path}:\n\n{out}"


# ══════════════════════════════════════════════════════════════════════════════
# SECTION 6 — SYSTEM & GIT
# ══════════════════════════════════════════════════════════════════════════════

@mcp.tool()
def disk_usage(system: str = "") -> str:
    """
    Show filesystem quota and usage on the HPC cluster.
    Reports $HOME, $WORK, and $SCRATCH usage and quota.
    Check this before starting a large analysis that will generate many files.
        system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    r = _ssh(
        "echo '=== Quota ===' && quota -s 2>/dev/null; "
        "echo '' && echo '=== Filesystem ===' && "
        "df -h $HOME $WORK $SCRATCH 2>/dev/null && "
        "echo '' && echo '=== Project dir size ===' && "
        f"du -sh {_project()}/results/ 2>/dev/null && "
        f"du -sh {_project()}/data/ 2>/dev/null"
    )
    return _fmt(r, "Could not retrieve disk usage.")


@mcp.tool()
def node_load(system: str = "") -> str:
    """
    Show current login node CPU and memory usage on the HPC cluster.
    Useful to check whether a login node is overloaded before running
    a lightweight interactive command.
        system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    r = _ssh("uptime && echo '' && free -h && echo '' && top -bn1 | head -15")
    return _fmt(r)


@mcp.tool()
def git_status(system: str = "") -> str:
    """
    Show git status and the 5 most recent commits in the project on the HPC cluster.
    system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    proj = _project()
    r = _ssh(
        f"cd {proj} && "
        "echo '=== git status ===' && git status --short && "
        "echo '' && echo '=== recent commits ===' && "
        "git log --oneline -5 2>&1"
    )
    return _fmt(r)


@mcp.tool()
def git_pull(system: str = "") -> str:
    """
    Pull the latest code from the remote repository into the project on the HPC cluster.
    Run this after pushing changes from your local machine so the cluster has the
    latest scripts before you submit a pipeline job.
        system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    r = _ssh(
        f"cd {_project()} && "
        "git pull origin $(git rev-parse --abbrev-ref HEAD) 2>&1",
        timeout=90,
    )
    return _fmt(r, "Already up to date.")


# ══════════════════════════════════════════════════════════════════════════════
# SECTION 7 — ESCAPE HATCH
# ══════════════════════════════════════════════════════════════════════════════

@mcp.tool()
def run_command(command: str, timeout: int = 120, system: str = "") -> str:
    """
    Run any shell command on the HPC login node (non-interactive bash).
    Use for anything not covered by the other tools.
    command: shell command string (avoid interactive programs like vim, top -i)
    timeout: seconds to wait before giving up (default 120)

    Examples:
      run_command("module list")
      run_command("module avail 2>&1 | grep -i samtools")
      run_command("wc -l /work/.../data/samples/*.fastq.gz")
      run_command("find /work/.../results -name '*.vcf.gz' | wc -l")
      run_command("conda env list")
        system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    r = _ssh(command, timeout=timeout)
    out = r["stdout"].strip()
    err_out = r["stderr"].strip()
    result = out
    if err_out:
        result += f"\n[stderr]: {err_out}"
    return result or "(no output)"


# ══════════════════════════════════════════════════════════════════════════════
# SECTION 8 — ANALYSIS CO-PILOT (fetch, interpret, submit)
# ══════════════════════════════════════════════════════════════════════════════

def _scp(remote_path: str, local_path: str, recursive: bool = False) -> dict:
    """Copy a file or directory from HPC to local via scp over ControlMaster."""
    host = _host()
    Path(local_path).parent.mkdir(parents=True, exist_ok=True)
    try:
        result = subprocess.run(
            ["scp", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
             "-o", f"ControlPath=~/.ssh/cm_%r@%h:%p"]
            + (["-r"] if recursive else [])
            + [f"{host}:{remote_path}", local_path],
            capture_output=True, text=True, timeout=300,
        )
        return {
            "stdout":     result.stdout,
            "stderr":     result.stderr,
            "returncode": result.returncode,
            "ok":         result.returncode == 0,
        }
    except subprocess.TimeoutExpired:
        return {"stdout": "", "stderr": "scp timed out (300s).", "returncode": -1, "ok": False}
    except Exception as e:
        return {"stdout": "", "stderr": str(e), "returncode": -1, "ok": False}


def _rsync(remote_path: str, local_path: str) -> dict:
    """Rsync a remote directory to local."""
    host = _host()
    Path(local_path).mkdir(parents=True, exist_ok=True)
    try:
        result = subprocess.run(
            ["rsync", "-az", "--progress",
             "-e", "ssh -o BatchMode=yes -o ConnectTimeout=8",
             f"{host}:{remote_path}/",
             f"{local_path}/"],
            capture_output=True, text=True, timeout=600,
        )
        return {
            "stdout":     result.stdout,
            "stderr":     result.stderr,
            "returncode": result.returncode,
            "ok":         result.returncode == 0,
        }
    except subprocess.TimeoutExpired:
        return {"stdout": "", "stderr": "rsync timed out (600s).", "returncode": -1, "ok": False}
    except Exception as e:
        return {"stdout": "", "stderr": str(e), "returncode": -1, "ok": False}


@mcp.tool()
def fetch_file(
    remote_path: str,
    local_path: str = "",
    system: str = "",
) -> str:
    """
    Copy a single file from the HPC cluster to your local machine via scp.
    After fetching, Claude can read the file directly and interpret results.

    remote_path: absolute path on HPC
    local_path:  destination on your local machine.
                 Defaults to ~/Downloads/hpc_results/<filename>

    Examples:
      fetch_file("/work/.../results/multiqc/multiqc_report.html")
      fetch_file("/work/.../results/variant_call/final_variants.vcf.gz",
                 "/tmp/variants.vcf.gz")
        system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    fname = Path(remote_path).name
    if not local_path:
        local_path = str(Path.home() / "Downloads" / "hpc_results" / fname)

    r = _scp(remote_path, local_path)
    if not r["ok"]:
        return f"scp failed: {r['stderr']}\nMake sure the remote path exists: {remote_path}"

    size = Path(local_path).stat().st_size if Path(local_path).exists() else 0
    return (
        f"✓  Fetched to local: {local_path}  ({size/1024/1024:.1f} MB)\n"
        f"   Remote was: {remote_path}\n\n"
        f"You can now read the file locally with Claude's Read tool:\n"
        f"  Read({local_path!r})"
    )


@mcp.tool()
def fetch_results(
    remote_dir: str = "",
    pattern: str = "*.csv,*.tsv,*.txt,*.html,*.png,*.pdf,*.json",
    local_dir: str = "",
    dry_run: bool = False,
    max_size_mb: float = 50.0,
    system: str = "",
) -> str:
    """
    Batch-fetch analysis result files from a remote directory on the HPC cluster
    to your local machine. Designed for pulling lightweight outputs (tables,
    reports, plots) rather than raw data files.

    remote_dir:   absolute path to a results directory on HPC.
                  Defaults to <project_dir>/results/
    pattern:      comma-separated glob patterns to include
                  (default: *.csv,*.tsv,*.txt,*.html,*.png,*.pdf,*.json)
    local_dir:    local destination directory.
                  Defaults to ~/Downloads/hpc_results/
    dry_run:      if True, list what would be fetched without downloading
    max_size_mb:  skip individual files larger than this (default 50 MB)

    Typical workflow:
      1. check_outputs(path="/work/.../results/")   — confirm files exist
      2. fetch_results(remote_dir="/work/.../results/", pattern="*.html,*.csv")
      3. "Read the fetched files and summarise the QC results"
         → Claude reads locally, interprets, suggests follow-up analyses

    Examples:
      fetch_results(remote_dir="/work/.../results/qc/")
      fetch_results(remote_dir="/work/.../results/", pattern="*.csv,*.png")
      fetch_results(remote_dir="/work/.../results/", dry_run=True)
        system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    proj = _project()
    if not remote_dir:
        remote_dir = f"{proj}/results"
    remote_dir = remote_dir.rstrip("/")

    if not local_dir:
        local_dir = str(Path.home() / "Downloads" / "hpc_results")

    patterns = [p.strip() for p in pattern.split(",") if p.strip()]

    # Build find command to list matching files under size limit
    find_parts = " -o ".join(f"-name '{p}'" for p in patterns)
    size_filter = f"-size -{int(max_size_mb * 1024)}k"
    find_cmd = (
        f"find {remote_dir} -maxdepth 4 \\( {find_parts} \\) {size_filter} "
        f"-not -path '*/.*' 2>/dev/null | sort | head -200"
    )

    list_r = _ssh(find_cmd, timeout=30)
    if not list_r["ok"] or not list_r["stdout"].strip():
        return (
            f"No matching files found in {remote_dir}\n"
            f"Pattern: {pattern}\n"
            f"Size limit: {max_size_mb} MB\n\n"
            f"Check the directory exists:\n"
            f"  list_dir('{remote_dir}')"
        )

    files = list_r["stdout"].strip().splitlines()

    if dry_run:
        lines = [f"Would fetch {len(files)} files to: {local_dir}/\n"]
        for f in files:
            lines.append(f"  {f}")
        return "\n".join(lines)

    fetched, failed = 0, 0
    results = []

    for remote_file in files:
        rel = remote_file[len(remote_dir):].lstrip("/")
        local_dest = str(Path(local_dir) / rel)
        r = _scp(remote_file, local_dest)
        if r["ok"]:
            results.append(f"  ✓  {rel}")
            fetched += 1
        else:
            results.append(f"  ✗  FAILED: {rel} — {r['stderr'][:80]}")
            failed += 1

    summary = f"Fetched {fetched} files to: {local_dir}/\n"
    if failed:
        summary += f"({failed} failed — check SSH connection or file permissions)\n"

    return (
        summary + "\n" + "\n".join(results) +
        f"\n\nNext steps:\n"
        f"  • Ask Claude to interpret: 'Read the files in {local_dir} and summarise the results'\n"
        f"  • Ask for plots: 'Plot the coverage depth distribution'\n"
        f"  • Ask for next steps: 'Based on these QC metrics, what filtering should I apply?'"
    )


@mcp.tool()
def submit_analysis(
    script: str,
    job_name: str = "claude_analysis",
    time: str = "2:00:00",
    memory: str = "32G",
    cpus: int = 4,
    partition: str = "normal",
    account: str = "",
    email: str = "",
    system: str = "",
) -> str:
    """
    Write and submit an arbitrary analysis script to the HPC cluster as a SLURM job.
    Use this to run new analyses, post-processing scripts, or sub-analyses on the cluster
    based on results you have already inspected.

    script:    full script content (bash, Rscript, python3, etc.) — include the shebang line
    job_name:  SLURM job name (default: claude_analysis)
    time:      wall time limit (default: 2:00:00)
    memory:    memory per node (default: 32G)
    cpus:      CPUs per task (default: 4)
    partition: SLURM partition (default: normal)
    account:   SLURM account/allocation. Defaults to the system's "account"
               in ~/.tacc_mcp.json; if neither is set the line is omitted
               and SLURM uses your default allocation.
    memory:    pass "" to omit --mem (some clusters, e.g. TACC Frontera,
               reject it because nodes are allocated whole)
    email:     email for job notifications (optional)

    Examples:
      submit_analysis(
          script=\"\"\"#!/bin/bash
    module load samtools
    samtools flagstat /work/.../results/sample1.bam > /work/.../results/sample1.flagstat
    \"\"\",
          job_name="flagstat", time="0:30:00", memory="4G", cpus=1
      )
        system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    proj = _project()
    acct = account or cfg.get("account", "")

    directives = [
        f"#SBATCH --job-name={job_name}",
        f"#SBATCH --output={proj}/logs/claude_jobs/{job_name}_%j.out",
        f"#SBATCH --error={proj}/logs/claude_jobs/{job_name}_%j.err",
        f"#SBATCH --time={time}",
        f"#SBATCH --cpus-per-task={cpus}",
        f"#SBATCH --partition={partition}",
    ]
    if memory:
        directives.append(f"#SBATCH --mem={memory}")
    if acct:
        directives.append(f"#SBATCH --account={acct}")
    if email:
        directives.append(f"#SBATCH --mail-user={email}")
        directives.append("#SBATCH --mail-type=END,FAIL")
    sbatch_header = "\n".join(directives)

    lines = script.strip().splitlines()
    if lines and lines[0].startswith("#!"):
        full_script = lines[0] + "\n" + sbatch_header + "\n\n" + "\n".join(lines[1:])
    else:
        full_script = "#!/bin/bash\n" + sbatch_header + "\n\n" + script.strip()

    r = _ssh(
        f"mkdir -p {proj}/logs/claude_jobs && "
        f"SCRIPT=$(mktemp {proj}/logs/claude_jobs/{job_name}_XXXXXX.sh) && "
        f"cat > $SCRIPT << 'CLAUDE_SCRIPT_EOF'\n{full_script}\nCLAUDE_SCRIPT_EOF\n"
        f"chmod +x $SCRIPT && "
        f"sbatch $SCRIPT 2>&1 && echo SCRIPT_PATH=$SCRIPT",
        timeout=30,
    )

    if not r["ok"]:
        return f"sbatch failed:\n{r['stderr']}\n\nScript that was attempted:\n{full_script[:500]}"

    out = r["stdout"].strip()
    job_id = ""
    for line in out.splitlines():
        if "Submitted batch job" in line:
            job_id = line.split()[-1]
    script_path = next((l.split("=", 1)[1] for l in out.splitlines() if l.startswith("SCRIPT_PATH=")), "")

    return (
        f"✓  Job submitted to HPC cluster ({cfg['name']})\n"
        f"   Job ID   : {job_id}\n"
        f"   Job name : {job_name}\n"
        f"   Script   : {script_path}\n"
        f"   Log out  : {proj}/logs/claude_jobs/{job_name}_{job_id}.out\n"
        f"   Log err  : {proj}/logs/claude_jobs/{job_name}_{job_id}.err\n\n"
        f"Monitor with:  job_status()\n"
        f"Read log with: read_log(path='{proj}/logs/claude_jobs/{job_name}_{job_id}.out')"
    )


@mcp.tool()
def run_remote_script(
    script: str,
    interpreter: str = "bash",
    timeout: int = 120,
    system: str = "",
) -> str:
    """
    Run a short script on the HPC login node and return its output directly.
    Use for lightweight operations that don't need a SLURM job — quick R/Python
    snippets, file inspection, data summaries, format validation, etc.
    For heavy computation use submit_analysis() instead.

    script:      script content to run (no shebang needed)
    interpreter: bash (default), python3, Rscript, python, awk, perl
    timeout:     seconds to wait (default 120 — use submit_analysis for longer jobs)

    Examples:
      run_remote_script(
          \"\"\"import pandas as pd
    df = pd.read_csv('/work/.../results/summary.tsv', sep='\\\\t')
    print(df.describe().to_string())
    \"\"\", interpreter="python3")

      run_remote_script(
          \"\"\"library(data.table)
    dt <- fread('/work/.../results/counts.tsv')
    print(summary(dt[, 2:5]))
    \"\"\", interpreter="Rscript")

      run_remote_script(
          \"\"\"samtools flagstat /work/.../results/sample1.bam
    \"\"\")
        system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    r = _ssh(
        f"SCRIPT=$(mktemp /tmp/claude_script_XXXXXX) && "
        f"cat > $SCRIPT << 'CLAUDE_EOF'\n{script}\nCLAUDE_EOF\n"
        f"{interpreter} $SCRIPT 2>&1; "
        f"rm -f $SCRIPT",
        timeout=timeout,
    )
    out = (r["stdout"] + r["stderr"]).strip()
    status = "✓" if r["ok"] else f"✗ (exit {r['returncode']})"
    return f"{status}  [{interpreter}]\n\n{out or '(no output)'}"


@mcp.tool()
def gwas_top_hits(
    sumstats_file: str,
    format: str = "auto",
    n: int = 50,
    pval_threshold: float = 5e-8,
    pval_col: str = "",
    system: str = "",
) -> str:
    """
    Extract the top GWAS hits from a summary statistics file on the HPC cluster.
    Returns the N most significant variants above the given p-value threshold.
    Claude will then interpret these hits biologically.

    sumstats_file:  absolute path to the summary stats file on HPC
                    (supports .gz compressed files)
    format:         file format: "auto" (detect), "regenie", "plink", "saige", "metal", "tsv"
                    "auto" tries to detect from header column names
    n:              number of top hits to return (default 50)
    pval_threshold: p-value threshold (default 5e-8 genome-wide significance)
    pval_col:       override p-value column name (for custom formats)

    Format details:
      regenie: LOG10P column (column 14) — converts -log10(p) to p
      plink:   P column
      saige:   p.value column
      metal:   P-value column
      tsv:     looks for P, PVAL, p_value, p-value column names

    Examples:
      gwas_top_hits("/work/.../results/gwas/trait1_chr1.regenie.gz")
      gwas_top_hits("/work/.../results/plink/trait2.assoc.logistic", format="plink")
      gwas_top_hits("/work/.../results/saige/trait3.txt", format="saige", n=100)
        system: which configured cluster to use (e.g. "ls6", "frontera").
            Defaults to default_system in ~/.tacc_mcp.json.
    """
    cfg, err = _require_cfg(system)
    if err:
        return err

    is_gz = sumstats_file.endswith(".gz")
    cat_cmd = f"zcat {sumstats_file}" if is_gz else f"cat {sumstats_file}"

    # First, peek at the header to auto-detect format
    header_r = _ssh(f"{cat_cmd} | head -1 2>&1")
    if not header_r["ok"]:
        return f"Could not read {sumstats_file}:\n{header_r['stderr']}"

    header = header_r["stdout"].strip()
    cols = header.split()

    # Detect format from header
    detected_format = format
    if format == "auto":
        if "LOG10P" in cols:
            detected_format = "regenie"
        elif "p.value" in cols or "p_value" in cols:
            detected_format = "saige"
        elif "P-value" in cols or "P.value" in cols:
            detected_format = "metal"
        elif "P" in cols or "PVAL" in cols:
            detected_format = "plink"
        else:
            detected_format = "tsv"

    log10_thresh = -__import__("math").log10(pval_threshold)

    if pval_col:
        # User-specified column name
        col_idx = cols.index(pval_col) + 1 if pval_col in cols else 0
        if col_idx == 0:
            return f"Column '{pval_col}' not found in header: {header}"
        script = (
            f"{cat_cmd} | awk 'NR==1{{print; next}} "
            f"${col_idx}+0 <= {pval_threshold} {{print}}' | "
            f"sort -k{col_idx} -g | head -{n}"
        )
    elif detected_format == "regenie":
        # LOG10P is column 14 in REGENIE output
        log10_col = cols.index("LOG10P") + 1 if "LOG10P" in cols else 14
        script = (
            f"{cat_cmd} | awk 'NR==1{{print; next}} "
            f"${log10_col}+0 >= {log10_thresh:.4f} {{print}}' | "
            f"sort -k{log10_col} -rn | head -{n}"
        )
    elif detected_format == "saige":
        pcol_name = "p.value" if "p.value" in cols else "p_value"
        col_idx = cols.index(pcol_name) + 1
        script = (
            f"{cat_cmd} | awk 'NR==1{{print; next}} "
            f"${col_idx}+0 <= {pval_threshold} {{print}}' | "
            f"sort -k{col_idx} -g | head -{n}"
        )
    elif detected_format == "metal":
        pcol_name = "P-value" if "P-value" in cols else "P.value"
        col_idx = cols.index(pcol_name) + 1
        script = (
            f"{cat_cmd} | awk 'NR==1{{print; next}} "
            f"${col_idx}+0 <= {pval_threshold} {{print}}' | "
            f"sort -k{col_idx} -g | head -{n}"
        )
    else:
        # PLINK or generic TSV — look for P, PVAL, etc.
        pcol_name = next((c for c in ["P", "PVAL", "P_VALUE", "p", "pval"] if c in cols), None)
        if not pcol_name:
            return (
                f"Could not identify p-value column in header:\n{header}\n\n"
                f"Use pval_col='<column_name>' to specify it manually."
            )
        col_idx = cols.index(pcol_name) + 1
        script = (
            f"{cat_cmd} | awk 'NR==1{{print; next}} "
            f"${col_idx}+0 <= {pval_threshold} {{print}}' | "
            f"sort -k{col_idx} -g | head -{n}"
        )

    r = _ssh(script, timeout=60)
    if not r["ok"] or not r["stdout"].strip():
        return (
            f"Could not extract top hits from {sumstats_file}:\n"
            f"{r['stderr'] or 'No variants passed the threshold.'}\n\n"
            f"Detected format: {detected_format}\nHeader: {header}"
        )

    lines = r["stdout"].strip().splitlines()
    header_line = lines[0] if lines else ""
    hits = lines[1:] if len(lines) > 1 else []

    return (
        f"Top {len(hits)} GWAS hits (p < {pval_threshold:.0e}) — format: {detected_format}\n"
        f"Source: {sumstats_file}\n"
        f"{'─'*80}\n"
        f"{header_line}\n"
        + "\n".join(hits)
        + f"\n\n[{len(hits)} variants above significance threshold]"
    )


if __name__ == "__main__":
    mcp.run()
