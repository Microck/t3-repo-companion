"""Run only with an isolated T3 home, its single disposable thread and two test repos."""
import json
import os
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

import companion as c


def verify_symlinked_home(workspace):
    """T3 reports paths through a symlinked home, while the companion resolves them."""
    real, link = workspace / "real", workspace / "link"
    repo = real / "orbit"
    (real / ".t3/scratch/thread").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", repo], check=True)
    subprocess.run(["git", "-C", repo, "remote", "add", "origin", "https://github.com/example/orbit.git"], check=True)
    (repo / "logo.svg").write_text("<svg/>")
    link.symlink_to(real, target_is_directory=True)
    real, repo = real.resolve(), repo.resolve()
    other = real / "other"
    subprocess.run(["git", "init", "-q", other], check=True)
    subprocess.run(["git", "-C", other, "remote", "add", "origin", "https://github.com/example/other.git"], check=True)
    (other / "shared.py").write_text("")
    (repo / "shared.py").symlink_to(other / "shared.py")
    linked = dict(runId="r", type="file_change", status="completed", fileName=str(repo / "shared.py"))
    assert c.detect([linked], "r") is None
    assert c.detect([linked | dict(fileName=str(link / "orbit/logo.svg"))], "r") == repo
    moved_scratch = workspace / "moved"
    (moved_scratch / "scratch/thread").mkdir(parents=True)
    (workspace / "t3").mkdir()
    (workspace / "t3/scratch").symlink_to(moved_scratch / "scratch", target_is_directory=True)
    with patch.object(c, "HOME", (workspace / "t3").resolve()):
        assert c.same(workspace / "t3/scratch", c.scratch())
        assert not c.durable((moved_scratch / "scratch/thread").resolve())
    thread = dict(id="t", projectId="s", worktreePath=str(link / ".t3/scratch/thread"), latestRunId="r",
                  latestRunCompletedAt=None, activeRunId="r", lineage=dict(relationshipToParent=None),
                  status="running")
    ended = dict(kind="thread.patched", threadId="t", location="active",
                 patch=dict(activeRunId=None, latestRunCompletedAt="2026-12-13T10:00:00Z"))
    scratch = dict(id="s", workspaceRoot=str(link / ".t3/scratch"))
    existing = dict(id="p", title="orbit", workspaceRoot=str(link / "orbit"), archivedAt=None, deletedAt=None)
    with patch.object(c, "HOME", real / ".t3"), patch.object(c.Path, "home", return_value=link):
        snapshot = dict(kind="snapshot", snapshot=dict(schemaVersion=2, threads=[thread]))
        completed, = c.finished_turns([snapshot, ended])
        for projects in ([scratch], [scratch, existing]):
            writes = []

            class Fake(c.Client):
                def projects(self, create=None):
                    if not create:
                        return dict(projects=projects)
                    writes.append(create)
                    return existing

                def call(self, method, **payload):
                    assert payload["target"]["projectId"] == "p"
                    return dict(cwd=str(link / "orbit"))

            Fake(0, "").assign(completed, repo)
            created = [w for w in writes if w["type"] == "project.create"]
            assert [w["workspaceRoot"] for w in created] == ([] if existing in projects else [str(link / "orbit")])
            assert writes[-1]["faviconPath"] == str(link / "orbit/logo.svg")


def verify(workspace):
    if not (c.HOME.parent == Path(tempfile.gettempdir()).resolve() and c.HOME.name.startswith("t3-companion-")):
        raise RuntimeError("Requires disposable test home")
    if os.name != "nt":
        # durable() rejects temporary folders, so this needs the same checkout location as the rest.
        verify_symlinked_home(workspace / "symlinked")
    runtime = json.loads(c.RUNTIME.read_text())
    assert runtime["host"] == "127.0.0.1"
    demo, sample = workspace / "site", workspace / "sample"
    for folder, slug in ((demo, "demo"), (sample, "sample"), (c.HOME / "temporary", "temporary")):
        subprocess.run(["git", "init", "-q", folder], check=True)
        subprocess.run(["git", "-C", folder, "remote", "add", "origin",
                        f"https://github.com/example/{slug}.git"], check=True)
    image = demo / ".github/assets/logo.svg"
    image.parent.mkdir(parents=True)
    image.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"><circle r="12"/></svg>')
    (sample / "README.md").write_text("![logo](sample-mark.svg)")
    (sample / "sample-mark.svg").write_bytes(image.read_bytes())
    assert c.logo(sample) == str(sample / "sample-mark.svg")
    change = dict(runId="r", type="file_change", status="completed", fileName=str(demo / "src/a.py"))
    command = dict(runId="r", type="command_execution", status="completed", exitCode=0,
                   input=f"Set-Location '{sample}'; bun test")
    assert c.detect([change, command], "r") is None
    assert c.detect([change, command | dict(runId="prior")], "r") is None
    assert c.detect([change | dict(fileName=str(c.HOME / "temporary/index.js"))], "r") is None
    link = dict(host="github.com", repository="Example/Demo")
    assert c.detect([change], "r", [link]) == demo
    assert c.detect([change], "r", [link | dict(repository="example/elsewhere")]) is None
    assert c.detect([change, command | dict(input=f"cd {sample}; custom-tool")], "r") is None
    wrapped = f"/bin/bash -lc 'cd {demo} && node --check index.js'"
    assert c.detect([command | dict(input=wrapped)], "r") == demo
    shell = json.dumps(r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe")
    script = json.dumps(f'Set-Location -LiteralPath "{sample}"; node --check index.js')
    powershell = command | dict(input=f"{shell} -Command {script}")
    assert c.detect([powershell], "r") == sample
    assert c.detect([change, powershell], "r") is None
    assert c.detect([powershell | dict(exitCode=1)], "r") is None
    assert c.detect([command | dict(input="pwsh -command " + json.dumps(f"git -C {demo} add ."))], "r") == demo
    for invalid in (f"{shell} -File {script}", f"other.exe -Command {script}",
                    f"{shell} -Command {script} extra", f'{shell} -Command "bad\\q"'):
        assert c.detect([command | dict(input=invalid)], "r") is None
    assert c.detect([command], "r") == sample
    assert c.detect([command | dict(input=f"cd {demo} && node --check index.js")], "r") == demo
    assert c.detect([command | dict(input=f"git -C {demo} add .")], "r") == demo
    assert c.detect([command | dict(input=f"git -C {demo} status")], "r") is None
    assert c.detect([command | dict(exitCode=1)], "r") is None
    assert c.detect([change | dict(fileName="relative")], "r") is None
    assert c.detect([change], "other") is None
    assert c.detect([change | dict(status="failed")], "r") is None
    with c.session() as token:
        client = c.Client(runtime["port"], token)

        def snapshot():
            events = client.request("orchestration.subscribeShell")
            try:
                return next(events)
            finally:
                events.close()

        thread, = snapshot()["snapshot"]["threads"]
        for _ in range(2):
            client.call("threads.moveWorkspace", threadId=thread["id"], target=dict(type="scratch"))
            initial = snapshot()
            started = dict(kind="thread.patched", threadId=thread["id"], location="active",
                           patch=dict(latestRunId="r", activeRunId="r"))
            ended = started | dict(patch=dict(activeRunId=None, latestRunCompletedAt="2026-12-13T10:00:00Z"))
            metadata = dict(kind="snapshot", resolvedRepositoryIdentityRoots=[], snapshot=dict(schemaVersion=2, threads=[]))
            completed, = c.finished_turns([initial, started, metadata, ended, ended])
            marked = ended | dict(patch=dict(latestRunCompletedAt="2026-12-13T10:00:00Z"))
            cleared = ended | dict(patch=dict(activeRunId=None))
            assert list(c.finished_turns([initial, started, marked, cleared, cleared])) == [completed]
            root = c.detect([change], completed["latestRunId"])
            assert root == demo
            client.assign(completed, root)
            project, = [p for p in client.projects()["projects"] if Path(p["workspaceRoot"]) == demo]
            moved, = snapshot()["snapshot"]["threads"]
            assert moved["projectId"] == project["id"] and moved["worktreePath"] is None
            assert project["title"] == "demo" and project["faviconPath"] == str(image)
            print("Verified", project["title"], project["faviconPath"])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
        verify(Path(folder))
