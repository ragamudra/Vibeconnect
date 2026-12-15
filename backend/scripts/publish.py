"""Publish the public site to Vercel from this Mac.

  .venv/bin/python backend/scripts/publish.py            # build + check only (nothing leaves the Mac)
  .venv/bin/python backend/scripts/publish.py --preview  # ...then deploy a preview URL
  .venv/bin/python backend/scripts/publish.py --prod     # ...then deploy to the live site

Steps (any failure stops everything):
  1. tests             backend test suite must pass
  2. website           frontend production build
  3. snapshot          with --preview/--prod, first answers the suggested questions that have no current
                       prepared answer (prepare_answers.py; costs a few cents, skip with --no-prepare); then a
                       fresh allowlisted database of Published profiles (build_public_db.py, with its checks)
  4. bundle            build/vercel/: app code, snapshot, website, public.env (non-secret settings only),
                       pinned requirements. Nothing else from the repo or backend/data is copied.
  5. size              installs the pinned packages for Linux into a scratch folder and measures the real
                       function size against Vercel's 500 MB Python limit
  6. secret scan       every bundled file is scanned for key patterns AND for every value in .env
                       (values are compared inside this script, never printed)
  7. deploy            only with --preview / --prod, via the Vercel CLI (`vercel deploy`)

Secrets (ANTHROPIC_API_KEY, KV_REST_API_*) are set in the Vercel project settings, never bundled.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
STAGE = ROOT / "build" / "vercel"
REPORT = ROOT / "build" / "publish-report.json"
VERCEL_LIMIT_MB = 500

REQUIREMENTS = """fastapi==0.168.0
starlette==1.10.0
SQLAlchemy==2.1.10
pydantic==2.14.4
pydantic-settings==2.16.4
httpx==0.29.0
PyYAML==6.0.4
"""
# Settings copied from .env into the bundle's public.env: models and limits only, never keys.
PUBLIC_SETTINGS = ["LLM_PROVIDER", "LLM_MODEL", "LLM_EFFORT", "CHAT_LLM_MODEL", "CHAT_LLM_EFFORT",
                   "ANTHROPIC_FALLBACKS", "EMBEDDING_PROVIDER", "EMBEDDING_MODEL",
                   "CHAT_DAILY_LIMIT", "CHAT_GLOBAL_DAILY_LIMIT", "SITE_LINK_URL", "SITE_LINK_LABEL"]
FIXED_SETTINGS = {"READ_ONLY": "true", "DATABASE_URL": "sqlite:///vibeconnect.db", "LLM_CACHE": "false",
                  "SEARCH_PROVIDER": "none", "OPEN_SIGNUP": "false", "ALLOW_DEMO_REVIEW": "false",
                  "SEED_DEMO": "false", "CORS_ORIGINS": ""}
SECRET = re.compile(r"sk-ant-|sk-or-|oc_sk|tvly-|AIza[0-9A-Za-z_\-]{20}|ghp_|github_pat_|-----BEGIN [A-Z ]*PRIVATE KEY")
SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|PRIVATE|SALT|SESSION|AUTH")
PYPROJECT = """[project]
name = "vibeconnect-public"
version = "1.0.0"
requires-python = ">=3.12"
dependencies = [
{deps}
]

[tool.vercel]
entrypoint = "app.main:app"
"""
VERCEL_JSON = {
    "$schema": "https://openapi.vercel.sh/vercel.json",
    # Website pages are a single-page app: any non-API path that is not a file serves index.html.
    "rewrites": [{"source": "/((?!api/).*)", "destination": "/index.html"}],
    "headers": [{"source": "/(.*)", "headers": [
        {"key": "X-Content-Type-Options", "value": "nosniff"},
        {"key": "Referrer-Policy", "value": "strict-origin-when-cross-origin"},
        {"key": "X-Frame-Options", "value": "DENY"}]}],
}


def step(n: int, title: str) -> None:
    print(f"\n[{n}/7] {title}", flush=True)


def run(cmd: list[str], cwd: Path, env: dict | None = None, quiet: bool = True) -> str:
    r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    if r.returncode != 0:
        tail = (r.stdout + r.stderr)[-2000:]
        raise SystemExit(f"Failed: {' '.join(cmd)}\n{tail}")
    return r.stdout if quiet else (print(r.stdout) or r.stdout)


def read_env(path: Path) -> dict[str, str]:
    out = {}
    if path.exists():
        for line in path.read_text().splitlines():
            m = re.match(r"\s*([A-Z0-9_]+)\s*=\s*(.*)$", line)
            if m:
                out[m.group(1)] = m.group(2).strip().strip('"').strip("'")
    return out


def dir_mb(p: Path) -> float:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) / 1e6


def build_bundle(env: dict[str, str]) -> dict:
    keep = STAGE / ".vercel"  # the Vercel project link survives rebuilds
    saved = None
    if keep.exists():
        saved = Path(tempfile.mkdtemp()) / ".vercel"
        shutil.copytree(keep, saved)
    shutil.rmtree(STAGE, ignore_errors=True)
    STAGE.mkdir(parents=True)
    if saved:
        shutil.copytree(saved, keep)

    shutil.copytree(BACKEND / "app", STAGE / "app", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(ROOT / "frontend" / "dist", STAGE / "public")
    shutil.copy2(ROOT / "build" / "public" / "vibeconnect.db", STAGE / "vibeconnect.db")
    (STAGE / "requirements.txt").write_text(REQUIREMENTS)
    deps = "\n".join(f'    "{line}",' for line in REQUIREMENTS.split())
    (STAGE / "pyproject.toml").write_text(PYPROJECT.format(deps=deps))
    (STAGE / "vercel.json").write_text(json.dumps(VERCEL_JSON, indent=2) + "\n")
    (STAGE / ".python-version").write_text("3.12\n")
    # Never upload local env files (the Vercel CLI writes .env.local with a token when linking).
    (STAGE / ".vercelignore").write_text(".env\n.env.*\n.env.local\n*.pem\n*.key\n")

    public = dict(FIXED_SETTINGS)
    public.update({k: env[k] for k in PUBLIC_SETTINGS if env.get(k)})
    (STAGE / "public.env").write_text("".join(f"{k}={v}\n" for k, v in public.items()))
    return public


def measure_size() -> dict:
    deps = Path(tempfile.mkdtemp(prefix="vc-deps-"))
    run([sys.executable, "-m", "pip", "install", "--quiet", "--target", str(deps), "--platform",
         "manylinux2014_x86_64", "--python-version", "3.12", "--only-binary=:all:", "-r",
         str(STAGE / "requirements.txt")], cwd=ROOT)
    sizes = {"packages_mb": round(dir_mb(deps), 1), "app_code_mb": round(dir_mb(STAGE / "app"), 1),
             "database_mb": round((STAGE / "vibeconnect.db").stat().st_size / 1e6, 1),
             "website_mb": round(dir_mb(STAGE / "public"), 1)}
    shutil.rmtree(deps, ignore_errors=True)
    # The website may also be copied into the function by Vercel; count it to be safe.
    sizes["function_total_mb"] = round(sum(sizes.values()), 1)
    sizes["limit_mb"] = VERCEL_LIMIT_MB
    sizes["headroom_mb"] = round(VERCEL_LIMIT_MB - sizes["function_total_mb"], 1)
    return sizes


def secret_scan(env: dict[str, str], public: dict[str, str]) -> list[str]:
    # Values of secret settings (by name). Plain settings such as base URLs equal code defaults by design.
    values = [v for k, v in env.items() if SECRET_NAME.search(k) and len(v) >= 8]
    problems = []
    for f in STAGE.rglob("*"):
        if not f.is_file() or ".vercel" in f.parts:
            continue
        data = f.read_bytes()
        if (f.name.startswith(".env") and f.name != "public.env") or f.suffix in (".pem", ".key"):
            problems.append(f"{f.relative_to(STAGE)}: forbidden file")
        text = data.decode("utf-8", "ignore")
        if SECRET.search(text):
            problems.append(f"{f.relative_to(STAGE)}: key-like pattern")
        if any(v in text for v in values):
            problems.append(f"{f.relative_to(STAGE)}: contains a value from .env")
    return problems


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--prod", action="store_true")
    ap.add_argument("--skip-tests", action="store_true")
    ap.add_argument("--no-prepare", action="store_true", help="do not prepare suggested-question answers")
    args = ap.parse_args()
    py = sys.executable
    env = read_env(ROOT / ".env")

    step(1, "tests")
    if args.skip_tests:
        print("  skipped")
    else:
        out = run([py, "-m", "pytest", "-q"], cwd=BACKEND)
        print("  " + out.strip().splitlines()[-1])

    step(2, "website build")
    node_env = {**os.environ, "PATH": f"/usr/local/bin:/opt/homebrew/bin:{os.environ.get('PATH', '')}"}
    # Absolute URLs in the social-share tags (og:url, og:image) need the public address.
    site_url = env.get("PUBLIC_SITE_URL", "").strip().rstrip("/")
    if not site_url.startswith("https://"):
        raise SystemExit("Set PUBLIC_SITE_URL=https://... in .env (the live address, used in social-share tags).")
    node_env["PUBLIC_SITE_URL"] = site_url
    run(["npm", "run", "build"], cwd=ROOT / "frontend", env=node_env)
    print(f"  frontend/dist: {dir_mb(ROOT / 'frontend' / 'dist'):.1f} MB")
    html = (ROOT / "frontend" / "dist" / "index.html").read_text()
    if "%SITE_URL%" in html or f'property="og:image" content="{site_url}/og-image.png"' not in html:
        raise SystemExit("Social-share tags were not filled in the built index.html.")
    if not (ROOT / "frontend" / "dist" / "og-image.png").exists():
        raise SystemExit("frontend/public/og-image.png is missing (render it with render_og_image.py).")
    print(f"  social tags: {site_url}/  ·  og-image.png 1200x627")

    step(3, "snapshot of Published profiles")
    if (args.preview or args.prod) and not args.no_prepare:
        # Suggested questions answered ahead of time; only missing or out-of-date ones cost anything.
        out = run([py, str(BACKEND / "scripts" / "prepare_answers.py"), "--json"], cwd=ROOT)
        prep = json.loads(out)
        print(f"  suggested-question answers: {prep['prepared']} prepared, {prep['already_current']} already "
              f"current, cost ${prep['usd']:.2f}" + (f", {len(prep['failed'])} failed" if prep["failed"] else ""))
    out = run([py, str(BACKEND / "scripts" / "build_public_db.py")], cwd=ROOT)
    snap = json.loads(out)
    print(f"  {snap['profiles']} profile(s): " + ", ".join(f"{t} {n}" for t, n in snap["rows"].items()))
    pa = snap["prepared_answers"]
    print(f"  prepared answers shipped: {pa['ready']} of {pa['suggested_questions']} suggested questions"
          + (f" ({pa['stale_removed']} out of date, removed)" if pa["stale_removed"] else ""))

    step(4, "bundle")
    public = build_bundle(env)
    print(f"  {STAGE.relative_to(ROOT)}/: " + ", ".join(sorted(p.name for p in STAGE.iterdir() if p.name != ".vercel")))
    print("  public.env: " + ", ".join(f"{k}={v}" for k, v in public.items()))

    step(5, "function size (measured)")
    sizes = measure_size()
    print("  " + ", ".join(f"{k} {v}" for k, v in sizes.items()))
    if sizes["headroom_mb"] < 50:
        raise SystemExit("Bundle too close to Vercel's limit; stop and slim the snapshot first.")

    step(6, "secret scan")
    problems = secret_scan(env, public)
    if problems:
        raise SystemExit("Refusing to publish:\n  " + "\n  ".join(problems))
    print(f"  clean ({sum(1 for f in STAGE.rglob('*') if f.is_file())} files checked)")

    REPORT.write_text(json.dumps({"snapshot": snap, "settings": public, "size": sizes}, indent=2))

    step(7, "deploy")
    if not (args.preview or args.prod):
        print(f"  not requested. Bundle ready at {STAGE}. Report: {REPORT}")
        return
    # A global install needs admin rights on many Macs; npx runs the Vercel CLI without installing it.
    vercel = ["vercel"] if shutil.which("vercel", path=node_env["PATH"]) else ["npx", "--yes", "vercel"]
    if not (STAGE / ".vercel" / "project.json").exists():
        raise SystemExit(f"Not linked to a Vercel project yet: cd {STAGE} && npx vercel link")
    cmd = vercel + ["deploy", "--yes"] + (["--prod"] if args.prod else [])
    r = subprocess.run(cmd, cwd=STAGE, env=node_env)
    if r.returncode != 0:
        raise SystemExit("vercel deploy failed (see above).")


if __name__ == "__main__":
    main()
