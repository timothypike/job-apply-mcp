"""
Phase 2 cron — Bedrock selection via venv subprocess.

The kiro cron sandbox runs system Python (3.9, no boto3).
This script is a thin wrapper: it finds pending jobs and invokes
the venv Python to do the actual Bedrock call and file writes.
"""
import json, os, subprocess, sys
from pathlib import Path

HERE = Path.home() / ".kiro" / "crew" / "workspace" / "job-apply-mcp"
VENV_PY = HERE / ".venv-tailor" / "bin" / "python"
WORKER = HERE / "tailor_phase2_worker.py"


def main(ctx):
    data_dir = HERE / "data"
    pending = sorted(data_dir.glob("slack-pending-*.json"))
    if not pending:
        return

    for hf in pending:
        try:
            d = json.loads(hf.read_text())
        except Exception:
            continue
        phase = d.get("phase", "")
        if phase in ("picked", "tailored", "failed"):
            continue

        jid = d["jid"]
        ctx.notify(f"slack-tailor-phase2: running Bedrock selection for job #{jid}...")

        result = subprocess.run(
            [str(VENV_PY), str(WORKER), str(jid)],
            capture_output=True, text=True,
            env={**os.environ, "AWS_DEFAULT_REGION": "us-east-1"},
            cwd=str(HERE),
        )
        output = result.stdout + result.stderr
        if result.returncode != 0:
            ctx.notify(f"slack-tailor-phase2: job #{jid} FAILED:\n{output[-400:]}")
        else:
            ctx.notify(f"slack-tailor-phase2: job #{jid} done — {output.strip()[:200]}")
        break  # one per wake
