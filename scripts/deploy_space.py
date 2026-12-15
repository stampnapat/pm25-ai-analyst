"""Create or update the Hugging Face Space for this app.

Needs a prior `hf auth login` (write token). Uploads the tracked source files only (no .env, no data),
and points the Space at the snapshot that the GitHub refresh workflow publishes.

    uvx --from huggingface_hub python scripts/deploy_space.py [--space owner/name]
"""

import argparse
import subprocess
from pathlib import Path

from huggingface_hub import HfApi

ROOT = Path(__file__).resolve().parents[1]
RELEASE = "https://github.com/stampnapat/pm25-ai-analyst/releases/download/snapshot-latest"


def main() -> None:
    api = HfApi()
    user = api.whoami()["name"]
    p = argparse.ArgumentParser()
    p.add_argument("--space", default=f"{user}/pm25-ai-analyst")
    args = p.parse_args()

    api.create_repo(args.space, repo_type="space", space_sdk="docker", exist_ok=True)
    api.add_space_variable(args.space, "PM25_SNAPSHOT_URL", f"{RELEASE}/snapshot.duckdb")
    api.add_space_variable(args.space, "PM25_BRIEF_URL", f"{RELEASE}/daily_brief.json")

    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True)
    files = [f for f in tracked.stdout.splitlines() if not f.startswith((".github/", "tests/", "evals/results/"))]
    api.upload_folder(
        repo_id=args.space, repo_type="space", folder_path=ROOT, allow_patterns=files,
        commit_message="Deploy from GitHub main",
    )
    print(f"https://huggingface.co/spaces/{args.space}")


if __name__ == "__main__":
    main()
