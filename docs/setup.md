# Setup and usage

Start a thread in **No project** and work in a local GitHub checkout. When the turn finishes, the companion moves the thread into the matching [T3 Code](https://github.com/pingdotgg/t3code) project. If the project is missing, it creates one using the repository name from origin.

For example, running `cd /home/me/work/orbit && node --check index.js` in a successful agent turn can move the thread to **orbit**. Future turns start in that checkout. Files stay where they were. To undo a move, use the thread menu in T3 and choose **Move to project**.

This independent utility runs on the same machine as the T3 server. It makes no model calls and requires no GitHub token. It uses T3's internal protocol, so a T3 update can break it. Tested with T3 Code Nightly 0.1.17-nightly.20261212.6133 on Windows and Ubuntu, and with 0.1.17-nightly.20261216.6303 on macOS.

## Run it

You need Git, Python 3.10 or later and a running T3 server with the bundled CLI. Check that the CLI is at `~/.t3/bin/t3.cmd` on Windows or `~/.local/bin/t3` on Linux and macOS. Use a writable directory outside your system temp folder.

### Windows (PowerShell)

```powershell
git clone https://github.com/Microck/t3-repo-companion.git
Set-Location t3-repo-companion
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe companion.py
```

For automatic startup, create a Task Scheduler task under your own account at sign-in. Use the full path to `.venv\Scripts\pythonw.exe` as the program and the quoted absolute path to `companion.py` as the argument. Disable the execution time limit and enable restart on failure.

### Linux

```sh
git clone https://github.com/Microck/t3-repo-companion.git ~/t3-repo-companion
cd ~/t3-repo-companion
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python companion.py
```

Stop the foreground process with Ctrl+C before enabling the optional systemd user service. The service expects the installation path above.

```sh
install -Dm644 t3-repo-companion.service ~/.config/systemd/user/t3-repo-companion.service
systemctl --user daemon-reload
systemctl --user enable --now t3-repo-companion
```

### macOS

Install it the same way as on Linux. Stop the foreground process with Ctrl+C before enabling the optional launchd agent. The agent expects the installation path above.

```sh
cp com.t3.repo-companion.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.t3.repo-companion.plist
```

Check `companion.log` beside the script for a connection message. Run one copy per T3 server. For linked devices, install it on each machine that owns threads. Set `T3CODE_HOME` if your server uses a different data directory.

## What qualifies

- A new, completed top-level scratch turn must contain a successful file change with an absolute path or a recognized command with an explicit working directory. Examples include npm tests, Cargo builds and Node syntax checks.
- Recognized work in the available history must point to a single checkout. Linked pull requests must agree with the GitHub origin. Merely mentioning a repository in chat does nothing.
- The companion skips temporary directories, T3 scratch checkouts and linked Git worktrees. It matches projects by checkout path, so two clones can have separate projects.
- It keeps existing icon overrides. Otherwise it looks for local SVG, PNG and ICO files in common asset directories and the README. If T3 is saving a checkpoint, it retries the move up to four times.

Detection is conservative but incomplete. Hidden tool activity, partial history and unfamiliar commands can cause missed or incorrect assignments. Events missed while disconnected are not replayed. A later qualifying turn can move a thread you returned to No project.

## Access and removal

The companion uses the local CLI to issue a temporary session with `orchestration:read` and `orchestration:operate`. It reads thread activity, which can include code and command output, and can update projects and move threads. It connects over loopback. Logs include thread IDs and project names. Review the script before running it on a machine with private work.

To stop automatic startup, end and disable the Windows task or run `systemctl --user disable --now t3-repo-companion` on Linux, or `launchctl bootout gui/$(id -u)/com.t3.repo-companion` and delete the plist on macOS. Removing the companion does not reverse previous moves or delete T3 projects.

## Verify with disposable data

Use a fresh T3 home named `t3-companion-<unique suffix>` directly under the system temp directory. Set `T3CODE_HOME` to that directory in both shells. Start T3 from that empty directory with `--base-dir` pointing to it, `--host 127.0.0.1`, an unused port and `--no-browser`. Leave its single default thread untouched.

From this checkout, run `verify.py` with the virtual environment's Python. It creates temporary repositories and uses fixture activity with real T3 project creation and thread moves. Stop the disposable server when done. Never point verification at your usual environment.

[Back to the README](../README.md)

