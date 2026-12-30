"""Durable backup of the screener's memory.

Why: the journal (every idea logged for the forward test, which is the evidence the whole screener depends on), the back-test result and the alert memory
live in GitHub's cache between runs. GitHub deletes caches that are not used for 7 days, so a quiet week could erase months of results.

What: `save` copies those files to a branch of your own repository (default `data-backup`) as a normal git commit, once per evening scan. `restore` brings
back any of them that are missing at the start of a run (an empty cache). Git history keeps every earlier version, so nothing is ever lost.

Safety rules:
  * `restore` never overwrites a file that already exists and is valid.
  * `save` never overwrites a journal in the backup with a much smaller one (a fresh start after a cache loss), and never backs up a corrupt file.
  * Neither command ever fails the scan: problems are printed and the exit code is 0.
  * The access token is passed as a git header and is never printed.
"""
import argparse
import base64
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
from typing import Callable, Dict, List, Optional

FILES = ("journal.json", "backtest.json", "swing_stats.json", "alert_state.json", "iv_history.json", "momentum.json", "flow.json", "hedgecall.json", "strategy_journal.json")
BRANCH = "data-backup"
IST = datetime.timedelta(hours=5, minutes=30)
SHRINK_GUARD = 0.5               # do not overwrite a backed-up journal with one holding less than half as many trades
MIN_TRADES_FOR_GUARD = 10


def _clean(text: str, secrets) -> str:
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return text.strip()[:300]


class Repo:
    """A throw-away clone used only to read and write the backup branch."""

    def __init__(self, remote: str, auth_token: Optional[str] = None, run: Optional[Callable] = None):
        self.remote, self.token = remote, auth_token
        self.header = ("AUTHORIZATION: basic " + base64.b64encode(("x-access-token:" + auth_token).encode()).decode()) if auth_token else None
        self.dir = tempfile.mkdtemp(prefix="screener-backup-")
        self._run = run or subprocess.run

    def git(self, *args, check: bool = True):
        cmd = ["git"] + (["-c", "http.extraheader=" + self.header] if self.header else []) + ["-c", "user.name=screener-backup", "-c", "user.email=screener-backup@users.noreply.github.com",
                                                                                           "-c", "init.defaultBranch=main", "-c", "protocol.file.allow=always"] + list(args)
        r = self._run(cmd, cwd=self.dir, capture_output=True, text=True, env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))      # never wait for a password prompt
        if check and r.returncode != 0:
            raise RuntimeError("git %s failed: %s" % (args[0], _clean(r.stderr or r.stdout, (self.token, self.header))))
        return r

    def open(self, branch: str) -> bool:
        """Clone the remote branch if it exists. Returns False when there is no backup yet (the first run)."""
        self.git("init", "-q")
        self.git("remote", "add", "origin", self.remote)
        r = self.git("fetch", "-q", "--depth=1", "origin", "+refs/heads/%s:refs/remotes/origin/%s" % (branch, branch), check=False)
        if r.returncode == 0:
            self.git("checkout", "-q", "-B", branch, "refs/remotes/origin/%s" % branch)
            return True
        self.git("symbolic-ref", "HEAD", "refs/heads/%s" % branch)
        return False

    def cleanup(self):
        shutil.rmtree(self.dir, ignore_errors=True)


def _read_json(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def trade_count(obj) -> int:
    t = (obj or {}).get("trades") if isinstance(obj, dict) else None
    return len(t) if isinstance(t, (dict, list)) else 0


def _remote_and_token(remote: Optional[str], env: Dict[str, str]):
    token = (env.get("GITHUB_TOKEN") or "").strip() or None
    if remote:
        return remote, token
    repo = (env.get("GITHUB_REPOSITORY") or "").strip()
    if not repo:
        raise RuntimeError("no remote given and GITHUB_REPOSITORY is not set")
    return "%s/%s.git" % ((env.get("GITHUB_SERVER_URL") or "https://github.com").rstrip("/"), repo), token


def save(data_dir: str, remote: Optional[str] = None, branch: str = BRANCH, env: Optional[Dict[str, str]] = None, files=FILES,
         now_utc: Optional[datetime.datetime] = None, out: Callable[[str], None] = print, run: Optional[Callable] = None) -> str:
    env = os.environ if env is None else env
    remote, token = _remote_and_token(remote, env)
    repo = Repo(remote, token, run)
    try:
        had = repo.open(branch)
        copied, notes = [], []
        for name in files:
            src, dst = os.path.join(data_dir, name), os.path.join(repo.dir, name)
            obj = _read_json(src)
            if obj is None:
                if os.path.exists(src):
                    notes.append("%s is not valid JSON: not backed up" % name)
                continue
            if name in ("journal.json", "strategy_journal.json") and os.path.exists(dst):
                old, new = trade_count(_read_json(dst)), trade_count(obj)
                if old >= MIN_TRADES_FOR_GUARD and new < SHRINK_GUARD * old:
                    notes.append("journal.json has %d trades but the backup has %d: NOT overwritten (a fresh start after a lost cache?). Restore it before the next run." % (new, old))
                    continue
            shutil.copyfile(src, dst)
            copied.append(name)
        for n in notes:
            out("Backup: " + n)
        repo.git("add", "-A")
        if repo.git("diff", "--cached", "--quiet", check=False).returncode == 0:
            msg = "Backup unchanged (%d file(s) checked)." % len(copied)
            out(msg)
            return msg
        stamp = ((now_utc or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)) + IST).strftime("%Y-%m-%d %H:%M IST")
        repo.git("commit", "-q", "-m", "Backup %s: %s" % (stamp, ", ".join(copied)))
        repo.git("push", "-q", "origin", "%s:refs/heads/%s" % (branch, branch))
        msg = "Backed up %s to branch %s." % (", ".join(copied), branch)
        out(msg)
        return msg
    finally:
        repo.cleanup()


def restore(data_dir: str, remote: Optional[str] = None, branch: str = BRANCH, env: Optional[Dict[str, str]] = None, files=FILES,
            out: Callable[[str], None] = print, run: Optional[Callable] = None) -> List[str]:
    env = os.environ if env is None else env
    remote, token = _remote_and_token(remote, env)
    repo = Repo(remote, token, run)
    restored: List[str] = []
    try:
        if not repo.open(branch):
            out("Backup: no backup branch yet; nothing to restore.")
            return restored
        os.makedirs(data_dir, exist_ok=True)
        for name in files:
            dst, src = os.path.join(data_dir, name), os.path.join(repo.dir, name)
            if _read_json(dst) is not None or not os.path.exists(src) or _read_json(src) is None:
                continue                                              # a valid local file is newer than the backup: keep it
            shutil.copyfile(src, dst)
            restored.append(name)
        out("Backup: restored %s from branch %s." % (", ".join(restored), branch) if restored else "Backup: nothing needed restoring.")
        return restored
    finally:
        repo.cleanup()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Back up or restore the screener's journal and results.")
    ap.add_argument("action", choices=["save", "restore"])
    ap.add_argument("--data", default=os.path.join("site", "data"))
    ap.add_argument("--remote", help="git remote (default: this GitHub repository)")
    ap.add_argument("--branch", default=BRANCH)
    a = ap.parse_args(argv)
    try:
        (save if a.action == "save" else restore)(a.data, a.remote, a.branch)
    except Exception as e:                                           # a backup problem must never fail a scan
        print("Backup %s skipped: %s" % (a.action, _clean(str(e), (os.environ.get("GITHUB_TOKEN"),))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
