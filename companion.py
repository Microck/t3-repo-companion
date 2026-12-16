import json
import logging
import os
import re
import shlex
import subprocess
import tempfile
import time
import uuid
from contextlib import contextmanager
from http.client import HTTPConnection
from logging.handlers import RotatingFileHandler
from pathlib import Path

WINDOWS = os.name == "nt"
if WINDOWS:
    import win32api
    import win32con
    import win32event
    import win32file
from websockets.sync.client import connect

HOME = Path(os.environ.get("T3CODE_HOME", Path.home() / ".t3")).resolve()
RUNTIME = HOME / "userdata/server-runtime.json"
CLI = Path.home() / (".t3/bin/t3.cmd" if WINDOWS else ".local/bin/t3")
PROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if WINDOWS else 0
GITHUB = re.compile(r"(?:https://github\.com/|(?:ssh://)?git@github\.com[:/])([\w.-]+/[\w.-]+?)(?:\.git)?/?", re.I)
POWERSHELL = re.compile(
    r'(?:"(?:[^"]*[\\/])?(?:powershell|pwsh)(?:\.exe)?"|(?:powershell|pwsh)(?:\.exe)?)'
    r'\s+-Command\s+(".*")', re.I,
)
LOCAL_PATH = r"""(?:"([^"]+)"|'([^']+)'|([^\s;&|]+))"""
LOCATION = re.compile(
    rf"(?:(?:cd|Set-Location|Push-Location)\s+(?:-LiteralPath\s+|-Path\s+)?|"
    rf"git\s+-C\s+|(?:npm|pnpm|bun)\s+--(?:prefix|dir|cwd)\s+){LOCAL_PATH}", re.I,
)
WORK = re.compile(
    rf"(?:cd|Set-Location|Push-Location)\s+(?:-LiteralPath\s+|-Path\s+)?{LOCAL_PATH}\s*(?:;|&&)\s*"
    r"(?:git\s+(?:commit|add|merge|rebase)|(?:npm|bun|pnpm|yarn|cargo|go)\s+(?:run\s+)?"
    r"(?:test|build|check|lint|typecheck)|node\s+--check|pytest|dotnet\s+(?:test|build))\b[^;&|\r\n]*",
    re.I,
)
DIRECT = re.compile(
    rf"(?:git\s+-C\s+{LOCAL_PATH}\s+(?:commit|add|merge|rebase)|"
    rf"(?:npm|pnpm|bun)\s+--(?:prefix|dir|cwd)\s+{LOCAL_PATH}\s+(?:run\s+)?"
    r"(?:test|build|check|lint|typecheck))\b[^;&|\r\n]*", re.I,
)


def same(path, root):
    # T3 keeps paths as given, so a symlinked home makes them differ from resolved ones.
    return Path(path).resolve() == root


def scratch():
    return (HOME / "scratch").resolve()


def via_home(root):
    """Spell a resolved path the way the user does when their home is a symlink."""
    home = Path.home()
    real = home.resolve()
    return home / root.relative_to(real) if root.is_relative_to(real) else root


def finished_turns(events):
    threads = {}
    fields = ("id", "projectId", "worktreePath", "latestRunId", "latestRunCompletedAt",
              "activeRunId", "lineage", "status")

    def remember(thread):
        threads[thread["id"]] = {key: thread.get(key) for key in fields}

    for event in events:
        kind = event["kind"]
        if kind == "snapshot":
            snapshot = event["snapshot"]
            if snapshot["schemaVersion"] != 2:
                raise RuntimeError("Unsupported shell")
            for initial in snapshot["threads"]:
                remember(initial)
            if "resolvedRepositoryIdentityRoots" not in event:
                logging.info("Connected to T3")
            snapshot = event = initial = None
            continue
        if kind == "thread.removed":
            threads.pop(event["threadId"], None)
            continue
        if kind == "thread.updated":
            thread = event["thread"]
        elif kind == "thread.patched" and event["threadId"] in threads:
            thread = threads[event["threadId"]] | event["patch"]
        else:
            continue
        old = threads.get(thread["id"], {})
        remember(thread)
        current = threads[thread["id"]]
        if (event["location"] != "active" or current["lineage"]["relationshipToParent"]
                or not current["worktreePath"]
                or not same(Path(current["worktreePath"]).parent, scratch())):
            continue
        if current["status"] != old.get("status"):
            logging.info("Scratch %s status=%s", current["id"], current["status"])
        if (current["latestRunId"] and old.get("latestRunId") == current["latestRunId"]
                and not current["activeRunId"]
                and current["latestRunCompletedAt"]
                and (old.get("activeRunId") or old.get("latestRunCompletedAt") != current["latestRunCompletedAt"])):
            yield current


def checkout(name):
    path = Path(name)
    if not path.is_absolute():
        return None
    if WINDOWS and (not re.match(r"^[A-Za-z]:[\\/]", name)
                    or win32file.GetDriveType(path.anchor) != win32con.DRIVE_FIXED):
        return None
    path = path.resolve()
    for root in (path, *path.parents):
        if (root / ".git").exists():
            return root
    return None


def changed_checkout(name):
    # A changed symlink can point into another checkout. Only trust it when both ends agree.
    root = checkout(str(Path(name).parent))
    return root if root == checkout(name) else None


def github_repo(root):
    if not (root / ".git").is_dir():
        return None
    remote = subprocess.run(
        ["git", "config", "--no-includes", "--file", root / ".git/config", "--get-all", "remote.origin.url"],
        capture_output=True, timeout=5, creationflags=PROCESS_FLAGS,
    )
    match = GITHUB.fullmatch(remote.stdout.decode().strip())
    return match.group(1) if match else None


def durable(root):
    excluded = [scratch(), Path(tempfile.gettempdir()).resolve()]
    if WINDOWS:
        excluded.append(Path("C:/Temp"))
    else:
        excluded.extend([Path("/tmp"), Path("/var/tmp"), Path("/dev/shm")])
    # macOS links /tmp and /var/tmp into /private, and roots arrive resolved.
    return not any(root.is_relative_to(folder.resolve()) for folder in excluded)


def logo(root):
    def local_image(name):
        if not name or ":" in name or name.startswith(("/", "\\")):
            return None
        image = (root / name).resolve()
        if (image.is_relative_to(root) and image.suffix.lower() in {".svg", ".png", ".ico"}
                and image.is_file() and 0 < image.stat().st_size <= 2_000_000):
            return str(image)
        return None

    folders = ("", "public", "app", "src/app", "assets", ".github/assets", "brand",
               "public/brand", "website/public", "website/public/brand", "website/assets")
    candidates = []
    stems = ("favicon", "app-icon", "icon", "app-mark", "logo", "mark")
    for folder in folders:
        directory = root / folder
        if not directory.is_dir() or not directory.resolve().is_relative_to(root):
            continue
        for file in directory.iterdir():
            name = file.stem.lower()
            for rank, stem in enumerate(stems):
                exact = name == stem
                branded = "brand" in Path(folder).parts and name.endswith("-" + stem)
                if exact or branded:
                    image = local_image(str(file.relative_to(root)))
                    if image:
                        candidates.append((rank, not exact, file.suffix != ".svg", image))
                    break
    if candidates:
        return min(candidates)[-1]
    readme = root / "README.md"
    if readme.is_file() and not readme.is_symlink():
        with readme.open("rb") as stream:
            intro = stream.read(4096).decode(errors="replace")
        for match in re.finditer(r"""<img\b[^>]*?src=["']([^"']+)["']|!\[[^]]*\]\(([^ )]+)""", intro, re.I):
            name = match[1] or match[2]
            if re.search(r"logo|icon|mark|brand", name, re.I) and (found := local_image(name)):
                return found
    return None


def detect(items, run_id, pull_requests=()):
    roots = set()
    locations = set()
    current_work = False
    for item in items:
        current = item["runId"] == run_id
        if item.get("deferredWork"):
            return None
        if item["status"] != "completed":
            continue
        if item["type"] == "file_change":
            current_work |= current
            paths = [p for c in item.get("changes", []) for p in (c["path"], c.get("oldPath")) if p]
            roots.update(changed_checkout(p) for p in paths or [item["fileName"]])
        elif item["type"] == "command_execution" and item.get("exitCode") == 0:
            command = item["input"].strip()
            if command.startswith(("/bin/bash ", "/usr/bin/bash ", "/bin/sh ", "/bin/zsh ")):
                argv = shlex.split(command)
                if len(argv) != 3 or argv[1] not in ("-c", "-lc"):
                    continue
                command = argv[2].strip()
            elif wrapper := POWERSHELL.fullmatch(command):
                # T3 JSON-quotes the script, including Windows paths and nested quotes.
                try:
                    command = json.loads(wrapper[1]).strip()
                except json.JSONDecodeError:
                    continue
            location = LOCATION.match(command)
            if not location:
                continue
            if len(re.findall(r"""(?:[A-Za-z]:[\\/]|(?<=[\s'"])/)""", command)) > 1:
                return None
            name = next(group for group in location.groups() if group)
            root = checkout(name)
            if root and current:
                locations.add(root)
            if WORK.fullmatch(command) or DIRECT.fullmatch(command):
                current_work |= current
                roots.add(root)
    if not current_work or len(roots) != 1 or None in roots or locations - roots:
        return None
    root = roots.pop()
    if not durable(root):
        return None
    repo = github_repo(root)
    if repo and all(pr["host"].lower() == "github.com" and pr["repository"].lower() == repo.lower()
                    for pr in pull_requests):
        return root
    return None


def cli(*args):
    return subprocess.check_output(
        [CLI, "auth", "session", *args, "--base-dir", HOME],
        timeout=20, stderr=subprocess.DEVNULL, creationflags=PROCESS_FLAGS,
    )


@contextmanager
def session():
    auth = json.loads(cli("issue", "--json", "--label", "T3 repo companion", "--ttl", "24h",
                          "--scope", "orchestration:read", "--scope", "orchestration:operate"))
    try:
        yield auth["token"]
    finally:
        cli("revoke", auth["sessionId"])


class CheckpointPending(Exception):
    pass


class Client:
    def __init__(self, port, token):
        self.port = port
        self.headers = {"Authorization": "Bearer " + token}

    def projects(self, create=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            if create:
                conn.request("POST", "/api/projects/mutate", json.dumps(create),
                             {**self.headers, "Content-Type": "application/json"})
            else:
                conn.request("GET", "/api/projects", headers=self.headers)
            response = conn.getresponse()
            if response.status != 200:
                raise RuntimeError(f"Project API HTTP {response.status}")
            return json.load(response)
        finally:
            conn.close()

    def request(self, method, **payload):
        with connect(f"ws://127.0.0.1:{self.port}/ws?orchestrationProtocol=2",
                     additional_headers=self.headers, proxy=None, max_size=64 << 20) as ws:
            ws.send(json.dumps(dict(_tag="Request", id="1", tag=method, payload=payload, headers=[])))
            until = time.monotonic() + (23 * 3600 if method == "orchestration.subscribeShell" else 20)
            while True:
                remaining = until - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                frame = json.loads(ws.recv(remaining))
                if frame["_tag"] == "Ping":
                    ws.send('{"_tag":"Pong"}')
                elif frame["_tag"] == "Chunk":
                    # T3 pauses a stream when its window of unacknowledged chunks fills.
                    ws.send(json.dumps(dict(_tag="Ack", requestId=frame["requestId"])))
                    yield from frame["values"]
                    del frame
                elif frame["_tag"] == "Exit":
                    if frame["exit"]["_tag"] != "Success":
                        if (method == "threads.moveWorkspace" and
                                "still saving a checkpoint" in json.dumps(frame["exit"])):
                            raise CheckpointPending
                        raise RuntimeError(method)
                    yield frame["exit"]["value"]
                    return

    def call(self, method, **payload):
        value, = self.request(method, **payload)
        return value

    def brand(self, project):
        if project.get("faviconPath") or project.get("projectIcon"):
            return project
        workspace = Path(project["workspaceRoot"])
        root = workspace.resolve()
        if durable(root) and (image := logo(root)):
            image = str(workspace / Path(image).relative_to(root))
            return self.projects(dict(type="project.update", commandId=str(uuid.uuid4()),
                                      projectId=project["id"], faviconPath=image))
        return project

    def assign(self, thread, root):
        if not durable(root):
            return
        projects = self.projects()["projects"]
        if not any(p["id"] == thread["projectId"] and same(p["workspaceRoot"], scratch())
                   for p in projects):
            return
        matches = [p for p in projects if same(p["workspaceRoot"], root)]
        if not matches:
            repo = github_repo(root)
            if not repo:
                return
            project = self.projects(dict(type="project.create", projectId=str(uuid.uuid4()),
                                         commandId=str(uuid.uuid4()), title=repo.split("/")[1],
                                         workspaceRoot=str(via_home(root))))
        elif len(matches) == 1 and not matches[0]["archivedAt"] and not matches[0]["deletedAt"]:
            project = matches[0]
        else:
            return
        moved = self.call("threads.moveWorkspace", threadId=thread["id"],
                          target=dict(type="project", projectId=project["id"]))
        if not same(moved["cwd"], root):
            raise RuntimeError("Unexpected destination")
        logging.info("Moved %s to %s", thread["id"], project["title"])
        try:
            self.brand(project)
        except Exception as error:
            logging.warning("Icon skipped for %s (%s)", project["id"], type(error).__name__)

    def completed(self, thread):
        detail = self.call("orchestration.getThreadProjection", threadId=thread["id"],
                           fields=["runs", "turnItems"])
        latest = max(detail["runs"], key=lambda run: run["ordinal"])
        if (latest["status"] != "completed" or latest["id"] != thread["latestRunId"]
                or detail["thread"]["projectId"] != thread["projectId"]):
            logging.info("Run no longer eligible for %s", thread["id"])
            return
        root = detect(detail["turnItems"], latest["id"], detail["thread"].get("pullRequests", []))
        if root:
            self.assign(thread, root)
        else:
            logging.info("No unique checkout for %s", thread["id"])

    def listen(self):
        for thread in finished_turns(self.request("orchestration.subscribeShell", acceptShellDeltas=True)):
            # A completed turn can still have a checkpoint in flight. Re-read the run on each retry.
            for delay in (0, 2, 5, 10, 20):
                if delay:
                    time.sleep(delay)
                try:
                    self.completed(thread)
                    break
                except CheckpointPending:
                    logging.info("Checkpoint pending for %s", thread["id"])
                except Exception as error:
                    reason = str(error) if type(error) is RuntimeError else type(error).__name__
                    logging.warning("Skipped %s (%s)", thread["id"], reason)
                    break
            else:
                logging.warning("Checkpoint still pending, skipped %s", thread["id"])


def main():
    if WINDOWS:
        mutex = win32event.CreateMutex(None, False, "Local\\T3RepoCompanion-" + HOME.name)
        if win32api.GetLastError() == 183:
            return
        watch = win32file.FindFirstChangeNotification(
            str(RUNTIME.parent), False, win32con.FILE_NOTIFY_CHANGE_FILE_NAME)
    logging.basicConfig(handlers=[RotatingFileHandler(Path(__file__).with_suffix(".log"),
                        maxBytes=256000, backupCount=1, encoding="utf-8")],
                        level=logging.INFO, format="%(asctime)s %(message)s")
    logging.info("Started pid=%s", os.getpid())
    while True:
        if WINDOWS and not RUNTIME.exists():
            win32event.WaitForSingleObject(watch, win32event.INFINITE)
            win32file.FindNextChangeNotification(watch)
            continue
        try:
            port = json.loads(RUNTIME.read_text())["port"]
            with session() as token:
                Client(port, token).listen()
        except Exception as error:
            logging.warning("Disconnected (%s)", type(error).__name__)
            time.sleep(30)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        logging.exception("Fatal listener failure")
        raise
