"""Set up a new fleet machine (Ubuntu; a Mac's PATH), from one command on a fleet machine.

Usage, from ``~/projects/django-strawberry-framework`` on any fleet machine::

    python3 docs/fleet/scripts/fleet_setup.py add <host>          # install everything on <host>
    python3 docs/fleet/scripts/fleet_setup.py add <host> --check  # read-only: what <host> still lacks
    python3 docs/fleet/scripts/fleet_setup.py mesh [--check]      # ssh both ways between every pair
    python3 docs/fleet/scripts/fleet_setup.py row <host>          # a machines.json row to paste
    python3 docs/fleet/scripts/fleet_setup.py verify <host>       # status, and the tools ssh finds

and on the new machine itself (``add`` copies this file there and runs it)::

    python3 fleet_setup.py box check
    python3 fleet_setup.py box install [--only STEP,...] [--skip KIND,...]
    python3 fleet_setup.py box write-path-block   # the ``path-block`` step's writer
    python3 fleet_setup.py box strays             # read-only: the stray check, run in the checkout

``docs/fleet/SETUP.md`` is the procedure around it: what to do before (Tailscale, an
ssh alias, this machine's key on the box), what this script does, and what stays by hand
(the agent CLI logins, the save-sync timer).

Steps
    ``box`` runs the ordered list :data:`STEPS`. Each step has a read-only check (done, or
    what is missing) and the shell lines that make it done; ``install`` runs only the
    steps whose check fails, in order, and stops at the first that fails, so a rerun
    picks up where the last one stopped and a finished box reruns as a no-op. A step is
    one of four kinds, and runs on the OSes its ``systems`` names (``platform.system()``:
    every step on Ubuntu; on macOS only ``path-block`` and the three reference-source steps,
    whose other steps stay by hand):

    ``sudo``
        Needs root (apt packages, user lingering). Every missing ``sudo`` step runs in
        one ``sudo sh -c`` before the rest, so a run asks for the password once; ``add``
        gives the ssh session a terminal for it.
    ``keys``
        Writes ssh material (the box's own key). Part of a normal run; an agent testing
        the script passes ``--skip keys``.
    ``user``
        Everything else, in the user's home and the checkout: uv, the CPython builds,
        node through nvm, the agent CLIs, pre-commit, the clone, its ``.venv``, its
        hook, direnv.
    ``hand``
        Never run: the check reports and the step prints what the maintainer does
        (logging in to Claude Code and Codex, installing the save-sync timer).

``path-block``
    The one PATH block every fleet machine carries, ``setup/files/path.sh`` between
    ``# >>> dsf-fleet path >>>`` / ``# <<< dsf-fleet path <<<`` lines, first in the file the
    login shell reads for every shell, a command ``ssh <host> <command>`` runs included:
    ``~/.zshenv`` on macOS (zsh), ``~/.bashrc`` on Linux (bash reads it for an ssh command;
    first, so above Ubuntu's interactive-only guard). The check (:func:`check_path_block`)
    reads only: done when the file starts with the block. The writer (``box
    write-path-block``, :func:`write_path_block`) creates the file when absent, else keeps it
    as ``<name>.bak-<seconds>`` and replaces the marked block (moved to the top) or prepends
    it; a file already as wanted is not touched. ``setup/ubuntu/personal.py``'s ``path-block``
    step runs this same check and writer, so there is one block file, one check and one writer.

Reference sources
    The two upstream trees ``AGENTS.md`` sends agents to, at the paths it names, on macOS and
    Linux alike, each at the version :data:`VERSIONS_FILE` pins:

    ``strawberry-django``
        ``~/projects/strawberry-django-main``: GitHub's source tarball of the pinned tag of
        strawberry-graphql-django (:data:`STRAWBERRY_DJANGO_ARCHIVE`), unpacked as a plain
        tree (no git). Its version is its ``pyproject.toml``'s raised by its ``RELEASE.md``,
        since upstream tags a release before it bumps the version
        (:func:`strawberry_django_version`). A tree at another version is replaced only when
        it equals its own version's tarball (``diff -r``, ``__pycache__`` and ``.DS_Store``
        aside), else left as it is and the step fails naming it
        (:func:`strawberry_django_lines`).
    ``django-graphene-filters``
        ``~/projects/django-graphene-filters``: an https clone of :data:`FILTERS_URL` at the
        pinned tag, detached (:func:`filters_lines`). Its status (:func:`filters_status`) is
        ``ok`` at the tag, ``ahead`` past it (a working checkout carrying the tag's history,
        which no step moves), ``behind`` short of it, else ``differs``. A checkout is moved
        forward only when it is clean, detached, from that origin, and behind the tag; one on a
        branch or with local changes is never changed.
    ``graphene-django``
        ``uv sync --frozen`` in that clone (:func:`graphene_django_lines`), so its ``.venv``
        holds the pinned graphene-django (:func:`graphene_django_version` reads its
        ``dist-info``); run only in a clean clone from that origin.

    Every ``git`` call reads through :func:`git_argv` (``--no-optional-locks``: a read never
    rewrites the index of someone's checkout) with the caller's ``GIT_*`` variables dropped.
    ``docs/fleet/scripts/fleet_update.py`` reports and applies the same three through these
    functions.

Strays
    :func:`strays` is the read-only check ``verify`` runs (``box strays`` on the box) and
    ``docs/fleet/scripts/fleet_update.py check`` reports; it deletes nothing. It names:

    - every git repository, worktree or bare repository of this repo under ``~``
      (:func:`is_this_repo`: its ``origin`` names django-strawberry-framework, it shares the
      checkout's root commit, or its ``.git`` file points into the checkout's git folder),
      other than the checkout itself and its ``.work/`` copies. The walk does not enter
      ``~/Library``, ``~/.nvm``, the trash folders, ``~/snap``, ``~/.npm``, on a Mac the
      folders macOS guards with a privacy prompt (``~/Documents`` and its kin), any ``.cache/uv``,
      any ``node_modules`` or ``.git`` folder, or the checkout's ``.work/``
      (:func:`is_pruned`); a ``.git`` file that is no ``gitdir:`` pointer (uv's
      ``sdists-*`` markers) is no repository.
    - every entry of ``~/projects`` but :data:`PROJECT_ENTRIES` (the checkout, the two
      reference folders, the agent rules files ``setup/ubuntu/personal.py`` writes, and
      Finder's ``.DS_Store``), unless the machine's ``machines.json`` row sets
      ``other_projects`` (a machine that also holds personal projects there; the other rules
      still apply).
    - every entry of ``~`` or ``~/projects`` that keeps this repo's files outside the checkout
      (:func:`leftovers`): one named for the repo (:data:`THIS_NAME`), or one holding an
      unpacked copy of the package, or an archive or a patch of the repo's files
      (:func:`holds_repo_files`). Lasting files belong in the checkout's ``.work/``
      (AGENTS.md). Dot entries, the folders the walk above does not enter, and git repositories
      (the first rule reads those) are left out. A git bundle, or notes naming no such file, is
      found by its name alone.

``mesh``
    Every ordered pair of machines in ``docs/fleet/machines.json`` (``--add HOST`` adds one
    the list does not hold yet) must reach the other as ``ssh -o BatchMode=yes <name>
    true``, since ``docs/fleet/scripts/fleet_sync.py`` and ``docs/fleet/scripts/fleet_stop.py`` call plain ssh
    both ways. For each failing pair ``a -> b`` it makes, in order: ``a``'s own key
    (``ssh-keygen`` when missing), a ``Host <b>`` block in ``a``'s ``~/.ssh/config`` with
    ``User <account>`` when ``ssh -G <b>`` on ``a`` names another account (the account is
    the one ``ssh -G <b>`` names here; the host name is left to Tailscale's MagicDNS),
    ``a``'s public key in ``b``'s ``authorized_keys``, and ``b``'s host key in ``a``'s
    ``known_hosts`` (``StrictHostKeyChecking=accept-new``: first use over the tailnet is
    trusted). This machine is reached directly, every other machine over one ssh from
    here; a machine this one cannot reach is reported and skipped. ``--check`` prints the
    matrix and changes nothing.

``row``
    Reads the box's cores and memory and prints a ``machines.json`` row: each weight is
    the box's share of a 6-core machine with 16 GiB (light) or 32 GiB (heavy), capped at 1
    and floored at 0.1; floors are the fleet's Linux ones, lowered for a box under 16 GiB.
    The list records no account names, so the row has none.

``verify``
    Runs ``docs/fleet/scripts/fleet_sync.py status`` here and on the box,
    ``docs/fleet/scripts/fleet_stop.py status`` here and the box's own
    ``docs/fleet/scripts/fleet_update.py check`` (every pinned tool against
    :data:`VERSIONS_FILE`, and its OS updates pending; it exits 1 on version drift), the box's
    own stray check (``box strays``, "Strays"), then requires plain (non-interactive) ``ssh
    <box> 'command -v uv git python3 node claude codex gh'`` to find every one of
    :data:`SSH_TOOLS`: read-only, nothing synced, installed or deleted.

Versions
    ``setup/versions.json`` (:data:`VERSIONS_FILE`) pins the version of every tool setup
    installs that can be pinned (nvm, node, npm, Codex, Claude Code, uv, pre-commit,
    osv-scanner, OpenCode) and of the reference sources (strawberry-django's tag,
    django-graphene-filters' tag, graphene-django); a tool whose vendor installer takes no
    version reads
    :data:`LATEST` (:data:`VENDOR_INSTALLERS`). Its ``apps`` object lists the desktop agent and
    dev apps ``fleet_update.py`` reports (macOS) and holds while they run (Linux), one line
    each (:func:`load_apps`). :func:`load_versions` is the pins' one reader, and
    the line builders below it (:func:`node_lines`, :func:`claude_lines`, ...) are the one way
    each tool is installed: the ``box`` steps here, ``setup/ubuntu/personal.py``'s osv-scanner,
    OpenCode and vendor steps, and ``docs/fleet/scripts/fleet_update.py apply`` all call them.
    ``add`` copies the file with the script, so a new box installs the pins. nvm is sourced
    without switching node (:func:`nvm`), and whatever runs under nvm's default node switches
    to it first (:func:`under_default`): sourcing alone leaves the node already on ``PATH``
    (the PATH block's, read when the shell began) in front.

``add`` accepts an Ubuntu box or a Mac (``uname -s``) and copies :data:`PUSHED` (this file,
the PATH block and the pins) under :data:`REMOTE_ROOT` there. Standard library only, Python 3.9
(macOS's system ``python3``; Ubuntu ships a newer one), so it runs on a box that has nothing
else yet.
"""

from __future__ import annotations

import argparse
import dataclasses
import getpass
import json
import os
import platform
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import zipfile
import zlib
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

    from typing_extensions import TypeIs

    #: Runs ``git -C <folder> <args>`` (:func:`git_argv`); returns its exit code and stdout.
    Git = Callable[[Path, Sequence[str]], tuple[int, str]]

ROOT = Path(__file__).resolve().parents[3]
MACHINES_FILE = ROOT / "docs" / "fleet" / "machines.json"
#: Where every fleet machine keeps the checkout (``docs/fleet/scripts/fleet_sync.py`` requires it).
REPO = "~/projects/django-strawberry-framework"
#: The rules files ``setup/ubuntu/personal.py`` writes into ``~/projects``.
RULES_FILES = ("AGENTS.md", "AGENTS_READ_THIS_FIRST.md")
#: The folder metadata macOS's Finder writes into any folder it shows.
FINDER_FILE = ".DS_Store"
#: The public repository a box clones from; pushes stay the maintainer's.
REPO_URL = "https://github.com/unaxy/django-strawberry-framework.git"
#: The CPython builds every machine carries; the last is ``python3`` (MACHINES.md section 2).
PYTHONS = (
    "3.10",
    "3.11",
    "3.12",
    "3.13",
    "3.14",
)
#: The one file of pinned tool versions (module docstring, "Versions").
VERSIONS_FILE = Path(__file__).resolve().parent / "setup" / "versions.json"
#: A ``versions.json`` value for a tool whose vendor installer takes no version.
LATEST = "latest"
#: The shape of an exact pin: digits and dots, an optional leading ``v`` (each pin goes into
#: shell lines and URLs, so nothing else is accepted).
PIN = re.compile(r"v?\d+(?:\.\d+)+")
#: A dotted version anywhere in a tool's output (:func:`version_of`).
VERSION = re.compile(r"\d+(?:\.\d+)+")
#: The folder every machine keeps its checkouts in, under the home folder.
PROJECTS = "projects"
#: strawberry-graphql-django's source tree (module docstring, "Reference sources").
STRAWBERRY_DJANGO_DIR = "strawberry-django-main"
STRAWBERRY_DJANGO_ARCHIVE = (
    "https://github.com/strawberry-graphql/strawberry-django/archive/refs/tags/{tag}.tar.gz"
)
#: django-graphene-filters' clone, whose ``.venv`` holds graphene-django.
FILTERS_DIR = "django-graphene-filters"
FILTERS_URL = "https://github.com/riodw/django-graphene-filters.git"
#: An ``origin`` naming that repository, over https or ssh.
FILTERS_ORIGIN = re.compile(r"[/:]riodw/django-graphene-filters(?:\.git)?/?$")
#: An ``origin`` naming this repository (module docstring, "Strays").
THIS_ORIGIN = re.compile(r"[/:]django-strawberry-framework(?:\.git)?/?$")
#: The folders whose files only this repository holds: the package and the example project.
THIS_FOLDERS = frozenset({"django_strawberry_framework", "fakeshop"})
#: An entry's name that names this repository (module docstring, "Strays").
THIS_NAME = re.compile(
    r"(?<![a-z0-9])(?:dsf|fakeshop|django[-_]strawberry[-_]framework)(?![a-z0-9])",
    re.IGNORECASE,
)
#: A patch's line naming a file of :data:`THIS_FOLDERS`.
THIS_PATCH_LINE = re.compile(
    rb"^(?:diff --git|\+\+\+|---) .*\b(?:django_strawberry_framework|fakeshop)/",
)
#: The archives and patches the stray check opens, by suffix, and the largest it reads.
TAR_SUFFIXES = (
    ".tar",
    ".tgz",
    ".txz",
    ".tar.gz",
    ".tar.bz2",
    ".tar.xz",
)
PATCH_SUFFIXES = (".patch", ".diff")
#: The package's folder: one outside every repository is an unpacked copy.
PACKAGE = "django_strawberry_framework"
#: Where a stray's files go instead, ending its reason.
KEEP_IN_WORK = "move what is worth keeping into .work/evidence/<stem>/"
MAX_READ_BYTES = 256 * 1024**2
#: Every entry ``~/projects`` may hold (module docstring, "Strays").
PROJECT_ENTRIES = frozenset(
    {
        REPO.rsplit("/", 1)[-1],
        STRAWBERRY_DJANGO_DIR,
        FILTERS_DIR,
        *RULES_FILES,
        FINDER_FILE,
    },
)
#: The machine list key letting a machine hold other entries in ``~/projects``.
OTHER_PROJECTS = "other_projects"
#: The installer of each tool pinned to :data:`LATEST`: it installs whatever is current.
VENDOR_INSTALLERS = {
    "muse": "https://dev.meta.ai/install.sh",
    "grok": "https://x.ai/cli/install.sh",
    "agy": "https://antigravity.google/cli/install.sh",
}
#: OpenCode 2's installer (``https://opencode.ai/install`` installs only OpenCode 1); it takes
#: the version in ``VERSION`` and installs to ``~/.opencode/bin``.
OPENCODE_INSTALLER = "https://opencode.ai/v2/install"
#: Sources nvm from ``$NVM_DIR`` (:func:`box_env` sets it) without switching node.
NVM_SOURCE = '. "$NVM_DIR/nvm.sh" --no-use'
#: Apt packages a fresh Ubuntu Desktop lacks, keyed by the command each provides.
APT_PACKAGES = {
    "git": "git",
    "rsync": "rsync",
    "curl": "curl",
    "direnv": "direnv",
    "tmux": "tmux",
    "rg": "ripgrep",
}
#: Where ``add`` puts this file and the files it reads on the box before the checkout exists.
REMOTE_ROOT = "~/.cache/dsf-fleet-setup"
#: The ``platform.system()`` values ``box`` supports.
LINUX = "Linux"
MACOS = "Darwin"
#: The one PATH block every fleet machine carries, whatever its OS (``path-block``).
PATH_BLOCK_FILE = Path(__file__).resolve().parent / "setup" / "files" / "path.sh"
PATH_MARK = "dsf-fleet path"
#: What ``add`` copies to the box: each local file and its path under :data:`REMOTE_ROOT`.
PUSHED = (
    (Path(__file__).resolve(), "fleet_setup.py"),
    (PATH_BLOCK_FILE, "setup/files/path.sh"),
    (VERSIONS_FILE, "setup/versions.json"),
)
#: The tools ``verify`` requires a non-interactive ``ssh <host> <command>`` to find.
SSH_TOOLS = (
    "uv",
    "git",
    "python3",
    "node",
    "claude",
    "codex",
    "gh",
)
#: The update script whose ``check`` ``verify`` runs on the box, relative to its checkout.
UPDATE_SCRIPT = "docs/fleet/scripts/fleet_update.py"
#: This script, relative to a checkout (``verify`` runs its ``box strays`` there).
SETUP_SCRIPT = "docs/fleet/scripts/fleet_setup.py"
#: ``docs/fleet/scripts/fleet.py``'s ``SSH_OPTIONS``, repeated (this file imports nothing).
SSH_OPTIONS = (
    "-o",
    "BatchMode=yes",
    "-o",
    "ConnectTimeout=5",
    "-o",
    "ServerAliveInterval=15",
    "-o",
    "ServerAliveCountMax=3",
)
#: The save-sync timer ``docs/fleet/scripts/fleet_sync.py schedule --install`` loads on Linux.
TIMER_UNIT = "dsf-fleet-pins.timer"
KINDS = (
    "sudo",
    "keys",
    "user",
    "hand",
)
DIRENV_HOOK = 'eval "$(direnv hook bash)"'
#: The one line ``ssh-keygen -t ed25519`` writes to its ``.pub`` file: type, key, comment.
PUBLIC_KEY = re.compile(r"ssh-ed25519 [A-Za-z0-9+/]{68}(?: [^\x00-\x1f\x7f]*)?")
#: The probe ``row`` runs on a box: cores, then total memory in KiB.
FACTS = "nproc; awk '/MemTotal/ {print $2}' /proc/meminfo"


@dataclasses.dataclass(frozen=True)
class Box:
    """The machine ``box`` runs on: its home, account, the checkout path and its OS."""

    home: Path
    user: str
    repo: Path
    repo_url: str = REPO_URL
    python_version: str = PYTHONS[-1]
    #: ``platform.system()``: :data:`LINUX` or :data:`MACOS`.
    system: str = dataclasses.field(default_factory=platform.system)

    @classmethod
    def here(cls, repo_url: str = REPO_URL, python_version: str = PYTHONS[-1]) -> Box:
        """Return this machine's box."""
        home = Path.home()
        return cls(
            home=home,
            user=getpass.getuser(),
            repo=home / REPO[2:],
            repo_url=repo_url,
            python_version=python_version,
        )

    @property
    def bin(self) -> Path:
        """The ``~/.local/bin`` folder, where uv, its Pythons, Claude Code and pre-commit go."""
        return self.home / ".local" / "bin"


@dataclasses.dataclass(frozen=True)
class Step:
    """One setup step: a read-only check and the shell lines that make it pass."""

    key: str
    kind: str
    title: str
    #: ``None`` when done, else what is missing.
    check: Callable[[Box], str | None]
    #: The ``bash -c`` lines that make it done (a ``hand`` step's are printed, never run).
    lines: Callable[[Box], list[str]]
    #: The OSes (``platform.system()``) the step runs on.
    systems: tuple[str, ...] = (LINUX,)


def box_env(box: Box) -> dict[str, str]:
    """Return the environment steps run in: ``~/.local/bin`` first, nvm's folder set."""
    env = dict(os.environ)
    env["PATH"] = f"{box.bin}{os.pathsep}{env.get('PATH', '/usr/bin:/bin')}"
    env["NVM_DIR"] = str(box.home / ".nvm")
    return env


def run_quiet(argv: Sequence[str], box: Box, cwd: Path | None = None) -> tuple[int, str]:
    """Run ``argv`` with the box's ``PATH``; return its exit code and stripped stdout."""
    try:
        completed = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            check=False,
            cwd=cwd,
            env=box_env(box),
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""
    return completed.returncode, completed.stdout.strip()


def nvm(command: str) -> str:
    """Return a shell line sourcing nvm without switching node, then running ``command``.

    For nvm's own commands (``nvm install``, ``nvm alias``, ``nvm version``); what must run
    under the default node goes through :func:`under_default`.
    """
    return f"{NVM_SOURCE} && {command}"


def under_default(command: str) -> str:
    """Return a shell line running ``command`` with nvm's default node first on ``PATH``.

    Sourcing ``nvm.sh`` switches to the default only when no nvm node is on ``PATH`` yet, so a
    caller whose ``PATH`` already holds another node (the PATH block's, read before a new
    default existed) would run that node's ``npm``; ``nvm use`` switches explicitly. It
    fails while nvm has no default alias.
    """
    return nvm(f"nvm use --silent default >/dev/null && {command}")


def missing(names: Iterable[str]) -> str | None:
    """Return the comma-joined ``names`` (``None`` when there are none)."""
    listed = list(names)
    return ", ".join(listed) if listed else None


#: ``json.loads``, its result typed ``object`` for the caller to narrow.
_loads: Callable[[str], object] = json.loads


def _is_object(value: object) -> TypeIs[dict[str, object]]:
    return isinstance(value, dict)


def _is_list(value: object) -> TypeIs[list[object]]:
    return isinstance(value, list)


def load_versions(path: Path = VERSIONS_FILE) -> dict[str, str]:
    """Return every tool's pinned version from ``path``: an exact release, or :data:`LATEST`.

    Raises:
        ValueError: the file is not JSON, its ``versions`` is not an object of non-empty
            strings, or a version is neither :data:`LATEST` nor an exact release (:data:`PIN`)
            (``OSError`` when it cannot be read).

    """
    document = _loads(path.read_text(encoding="utf-8"))
    versions = document.get("versions") if _is_object(document) else None
    if not _is_object(versions) or not versions:
        msg = f"{path}: 'versions' must be a non-empty object"
        raise ValueError(msg)
    pins: dict[str, str] = {}
    for tool, version in versions.items():
        if not isinstance(version, str) or not version.strip():
            msg = f"{path}: {tool}'s version must be a non-empty string"
            raise ValueError(msg)
        if version.strip() != LATEST and not PIN.fullmatch(version.strip()):
            msg = (
                f"{path}: {tool}'s version {version!r} is neither {LATEST!r} nor an exact release"
            )
            raise ValueError(msg)
        pins[tool] = version.strip()
    return pins


def version_of(text: str) -> str:
    """Return the first dotted version in ``text`` (``v26.13.1`` reads ``26.13.1``), else ``""``."""
    found = VERSION.search(text)
    return found.group(0) if found else ""


def numbers(version: str) -> tuple[int, ...]:
    """Return ``version``'s numbers (``""`` and ``latest`` read as none)."""
    found = version_of(version)
    return tuple(int(part) for part in found.split(".")) if found else ()


def pinned(tool: str, path: Path = VERSIONS_FILE) -> str:
    """Return ``tool``'s pinned version (:func:`load_versions`).

    Raises:
        ValueError: as :func:`load_versions`, or ``path`` pins no ``tool``.

    """
    pins = load_versions(path)
    if tool not in pins:
        msg = f"{path} pins no {tool!r}"
        raise ValueError(msg)
    return pins[tool]


#: The fields of one ``apps`` entry in ``versions.json``, each a ``name=value`` word.
APP_FIELDS = (
    "family",
    "bundle",
    "cask",
    "apt",
)
#: What each field may hold: a family name, a macOS bundle id, a Homebrew cask token, an apt
#: package (rendered into the sudoers rule, so nothing a shell or sudoers reads specially).
APP_VALUES = {
    "family": re.compile(r"[a-z][a-z0-9-]*"),
    "bundle": re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]*"),
    "cask": re.compile(r"[a-z0-9][a-z0-9.@+-]*"),
    "apt": re.compile(r"[a-z0-9][a-z0-9.+-]+"),
}


@dataclasses.dataclass(frozen=True)
class App:
    """One desktop agent or dev app: its product family and where each OS keeps it."""

    name: str
    family: str
    #: The macOS bundle id (``CFBundleIdentifier``); ``""``: none on macOS.
    bundle: str = ""
    #: The Homebrew cask token ``brew info --cask`` reads the latest release from.
    cask: str = ""
    #: The Linux apt package; ``""``: none on Linux.
    apt: str = ""


def load_apps(path: Path = VERSIONS_FILE) -> tuple[App, ...]:
    """Return the desktop apps ``path``'s ``apps`` object lists, one line each.

    Each entry maps the app's name to space-separated ``field=value`` words over
    :data:`APP_FIELDS` (``family`` required, the rest optional, none repeated); a file
    without ``apps`` lists none.

    Raises:
        ValueError: the file is not JSON, ``apps`` is not an object of such strings, or a
            value is not what :data:`APP_VALUES` allows (``OSError`` when it cannot be read).

    """
    document = _loads(path.read_text(encoding="utf-8"))
    listed = document.get("apps", {}) if _is_object(document) else None
    if not _is_object(listed):
        msg = f"{path}: 'apps' must be an object"
        raise ValueError(msg)
    apps: list[App] = []
    for name, text in listed.items():
        if not isinstance(text, str) or not text.strip():
            msg = f"{path}: app {name!r} must be a non-empty string of field=value words"
            raise ValueError(msg)
        fields: dict[str, str] = {}
        for word in text.split():
            field, equals, value = word.partition("=")
            pattern = APP_VALUES.get(field)
            if not equals or pattern is None or field in fields or not pattern.fullmatch(value):
                msg = f"{path}: app {name!r}: {word!r} is no {'/'.join(APP_FIELDS)}=value word"
                raise ValueError(msg)
            fields[field] = value
        if not name.strip() or "family" not in fields:
            msg = f"{path}: app {name!r} needs a name and a family"
            raise ValueError(msg)
        apps.append(
            App(
                name,
                fields["family"],
                fields.get("bundle", ""),
                fields.get("cask", ""),
                fields.get("apt", ""),
            ),
        )
    return tuple(apps)


def nvm_lines(version: str, profile: str = "~/.bashrc") -> list[str]:
    """Return the line installing nvm ``version`` (an update keeps the shell files: ``/dev/null``)."""
    url = f"https://raw.githubusercontent.com/nvm-sh/nvm/{version}/install.sh"
    return [f"curl -fsSL {url} | PROFILE={profile} bash"]


def node_lines(version: str, previous: str = "") -> list[str]:
    """Return the line installing node ``version`` through nvm and making it nvm's default.

    ``previous`` (a node nvm holds) has its global packages installed again under the new one.
    It needs no default alias yet (a fresh box has none): ``nvm install`` names its version.
    """
    carry = f" --reinstall-packages-from={shlex.quote(previous)}" if previous else ""
    wanted = shlex.quote(version)
    return [nvm(f"nvm install {wanted}{carry} && nvm alias default {wanted}")]


def npm_global_lines(package: str, version: str) -> list[str]:
    """Return the line installing ``package`` at ``version`` globally under nvm's default node."""
    return [under_default(f"npm install -g {shlex.quote(f'{package}@{version}')}")]


def claude_lines(version: str) -> list[str]:
    """Return the line running Claude Code's native installer for ``version``."""
    return [f"curl -fsSL https://claude.ai/install.sh | bash -s {shlex.quote(version)}"]


def uv_lines(version: str, *, modify_path: bool = True) -> list[str]:
    """Return the line running uv's installer for ``version`` (``modify_path`` off: no shell file)."""
    keep = "" if modify_path else "UV_NO_MODIFY_PATH=1 "
    return [f"curl -LsSf https://astral.sh/uv/{version}/install.sh | {keep}sh"]


def pre_commit_lines(version: str) -> list[str]:
    """Return the line installing pre-commit ``version`` as a uv tool."""
    return [f"uv tool install {shlex.quote(f'pre-commit=={version}')}"]


#: osv-scanner's release asset suffix per ``platform.system()`` and ``platform.machine()``.
OSV_ASSETS = {
    (LINUX, "x86_64"): "linux_amd64",
    (LINUX, "aarch64"): "linux_arm64",
    (MACOS, "arm64"): "darwin_arm64",
    (MACOS, "x86_64"): "darwin_amd64",
}


def osv_lines(
    folder: Path,
    version: str,
    system: str,
    machine: str,
) -> list[str]:
    """Return the lines putting osv-scanner ``version``'s release binary in ``folder``.

    Raises:
        ValueError: osv-scanner publishes no binary for ``system`` on ``machine``.

    """
    asset = OSV_ASSETS.get((system, machine))
    if asset is None:
        msg = f"osv-scanner has no release binary for {system} {machine}"
        raise ValueError(msg)
    base = "https://github.com/google/osv-scanner/releases/download"
    target = shlex.quote(str(folder / "osv-scanner"))
    url = f"{base}/{version}/osv-scanner_{asset}"
    return [
        f"mkdir -p {shlex.quote(str(folder))}",
        (
            f"curl -fsSL --retry 3 -o {target}.dsf-tmp {url} && chmod 755 {target}.dsf-tmp "
            f"&& mv {target}.dsf-tmp {target}"
        ),
    ]


def opencode_lines(version: str) -> list[str]:
    """Return the line running OpenCode 2's installer for ``version``.

    ``--no-modify-path``: the PATH block (``setup/files/path.sh``) already carries
    ``~/.opencode/bin``, so no shell file is edited.
    """
    get = f"curl -fsSL --retry 3 --proto '=https' {OPENCODE_INSTALLER}"
    return [f"{get} | VERSION={shlex.quote(version)} bash -s -- --no-modify-path"]


def vendor_lines(url: str) -> list[str]:
    """Return the line piping a vendor's installer (a :data:`LATEST` tool's) into bash."""
    return [f"curl -fsSL --retry 3 --proto '=https' {url} | bash"]


# Reference sources (module docstring, "Reference sources").

#: A ``pyproject.toml`` line naming the version.
PROJECT_VERSION = re.compile(r'version\s*=\s*"([^"]*)"')
#: The line of strawberry-django's ``RELEASE.md`` saying which number the next release raises.
RELEASE_TYPE = re.compile(
    r"^release type:[ \t]*(major|minor|patch)[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
#: The statuses that leave a reference checkout as it is: at its pin, or past it.
PRESENT = ("ok", "ahead")
#: The ``case`` pattern an ``origin`` naming django-graphene-filters matches in a shell line.
FILTERS_ORIGIN_CASE = "|".join(
    f"*[/:]riodw/django-graphene-filters{tail}" for tail in ("", ".git", "/")
)


def git_argv(folder: Path, args: Sequence[str]) -> list[str]:
    """Return the ``git`` command running ``args`` in ``folder``, never taking optional locks."""
    return [
        "git",
        "--no-optional-locks",
        "-C",
        str(folder),
        *args,
    ]


def git_env(env: Mapping[str, str]) -> dict[str, str]:
    """Return ``env`` less every ``GIT_*`` variable (a caller's ``GIT_DIR`` aims git elsewhere)."""
    return {name: value for name, value in env.items() if not name.startswith("GIT_")}


def box_git(box: Box) -> Git:
    """Return the :data:`Git` runner on ``box``: its ``PATH``, no ``GIT_*`` variable."""
    env = git_env(box_env(box))

    def git(folder: Path, args: Sequence[str]) -> tuple[int, str]:
        try:
            completed = subprocess.run(
                git_argv(folder, args),
                capture_output=True,
                text=True,
                check=False,
                env=env,
                timeout=60,
            )
        except (OSError, subprocess.TimeoutExpired):
            return 127, ""
        return completed.returncode, completed.stdout.strip()

    return git


def strawberry_django_version(home: Path) -> str:
    """Return the release ``~/projects/strawberry-django-main`` holds.

    The ``version`` of its ``pyproject.toml``'s ``[project]`` table, when it is an exact
    release (:data:`PIN`); ``""`` when the tree, the file or such a version is absent.
    Upstream tags a release before the commit that bumps that version and deletes
    ``RELEASE.md``, so tag 0.82.1's tree names 0.82.0 beside a ``RELEASE.md`` of type
    ``patch``: a tree with one is the release it announces (:data:`RELEASE_TYPE`).
    """
    tree = home / PROJECTS / STRAWBERRY_DJANGO_DIR
    try:
        text = (tree / "pyproject.toml").read_text(encoding="utf-8")
    except (OSError, ValueError):
        return ""
    try:
        announced = RELEASE_TYPE.search((tree / "RELEASE.md").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        announced = None
    section = ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            section = stripped
            continue
        found = PROJECT_VERSION.fullmatch(stripped) if section == "[project]" else None
        if found:
            version = found.group(1)
            if not PIN.fullmatch(version):
                return ""
            return _raised(version, announced.group(1).lower()) if announced else version
    return ""


def _raised(version: str, release_type: str) -> str:
    """Return the ``release_type`` (``major``, ``minor``, ``patch``) release after ``version``."""
    at = ("major", "minor", "patch").index(release_type)
    parts = [*numbers(version), 0, 0][:3]
    return ".".join(
        str(part)
        for part in [
            *parts[:at],
            parts[at] + 1,
            0,
            0,
        ][:3]
    )


def graphene_django_version(home: Path) -> str:
    """Return the graphene-django the django-graphene-filters clone's ``.venv`` holds ('' none)."""
    lib = home / PROJECTS / FILTERS_DIR / ".venv" / "lib"
    prefix, suffix = "graphene_django-", ".dist-info"
    found = sorted(lib.glob(f"python*/site-packages/{prefix}*{suffix}"))
    return found[-1].name[len(prefix) : -len(suffix)] if found else ""


def filters_described(home: Path, git: Git) -> str:
    """Return ``git describe --tags --always`` of the django-graphene-filters clone ('' none)."""
    folder = home / PROJECTS / FILTERS_DIR
    if not folder.exists():
        return ""
    code, described = git(folder, ["describe", "--tags", "--always"])
    return described if code == 0 else ""


def filters_status(home: Path, pin: str, git: Git) -> tuple[str, str]:
    """Return the django-graphene-filters clone's status against tag ``pin``, and why.

    ``missing``; ``differs`` (no checkout of its own, another ``origin``, or diverged from the
    tag); ``behind`` (short of the tag, or the tag not fetched); ``ok`` at the tag; ``ahead``
    past it. Local changes are named in the detail. Read-only.
    """
    folder = home / PROJECTS / FILTERS_DIR
    if not folder.exists():
        return "missing", ""
    code, top = git(folder, ["rev-parse", "--show-toplevel"])
    if code or Path(top).resolve() != folder.resolve():
        return "differs", "not a git checkout of its own"
    _, origin = git(folder, ["config", "--get", "remote.origin.url"])
    if not FILTERS_ORIGIN.search(origin):
        return "differs", f"its origin is {origin or 'unset'}, not {FILTERS_URL}"
    _, head = git(
        folder,
        [
            "rev-parse",
            "--verify",
            "--quiet",
            "HEAD",
        ],
    )
    code, wanted = git(
        folder,
        [
            "rev-parse",
            "--verify",
            "--quiet",
            f"refs/tags/{pin}^{{commit}}",
        ],
    )
    _, changes = git(folder, ["status", "--porcelain"])
    notes = ["local changes"] if changes else []
    if code:
        status = "behind"
        notes.insert(0, f"tag {pin} is not fetched")
    elif head == wanted:
        status = "ok"
    elif (
        git(
            folder,
            [
                "merge-base",
                "--is-ancestor",
                wanted,
                head,
            ],
        )[0]
        == 0
    ):
        status = "ahead"
    elif (
        git(
            folder,
            [
                "merge-base",
                "--is-ancestor",
                head,
                wanted,
            ],
        )[0]
        == 0
    ):
        status = "behind"
    else:
        status = "differs"
        notes.insert(0, f"diverged from {pin}")
    return status, "; ".join(notes)


def _refuse(message: str) -> str:
    """Return the shell group printing ``message`` to stderr and failing the line."""
    return f"{{ echo {shlex.quote(message)} >&2; exit 1; }}"


def _filters_guard() -> list[str]:
    """Return the shell lines failing unless ``$d`` is a clean django-graphene-filters clone."""
    folder = f"~/{PROJECTS}/{FILTERS_DIR}"
    return [
        (
            '[ "$(git -C "$d" rev-parse --show-toplevel 2>/dev/null)" = "$(cd "$d" && pwd -P)" ] '
            f"|| {_refuse(f'{folder} is not a git checkout of its own; left as it is')}"
        ),
        (
            f'case "$(git -C "$d" config --get remote.origin.url)" in {FILTERS_ORIGIN_CASE}) ;; '
            f"*) {_refuse(f'{folder} has another origin than {FILTERS_URL}; left as it is')} ;; "
            "esac"
        ),
        (
            '[ -z "$(git --no-optional-locks -C "$d" status --porcelain)" ] '
            f"|| {_refuse(f'{folder} has local changes; left as it is')}"
        ),
    ]


def strawberry_django_lines(
    pin: str,
    installed: str,
    archive: str = STRAWBERRY_DJANGO_ARCHIVE,
) -> list[str]:
    """Return the line putting strawberry-django's ``pin`` tarball at ``~/projects``.

    ``installed`` is the version the tree there names (``""``: none). The new tree is unpacked
    in a scratch folder under ``~/.cache/dsf-fleet-setup`` first; a tree already there is
    replaced only when it equals its own ``installed`` release's tarball, else the line fails
    and leaves it as it is (as it does a tree naming no version).
    """
    folder = f"~/{PROJECTS}/{STRAWBERRY_DJANGO_DIR}"

    def fetch(into: str, tag: str) -> str:
        url = shlex.quote(archive.format(tag=tag))
        return (
            f'mkdir "$t"/{into} && curl -fsSL --retry 3 {url} '
            f'| tar -xzf - --strip-components=1 -C "$t"/{into}'
        )

    if installed:
        old = f"{'v' if pin.startswith('v') and not installed.startswith('v') else ''}{installed}"
        existing = [
            fetch("old", old),
            (
                f'diff -rq -x __pycache__ -x {FINDER_FILE} "$t"/old "$d" >/dev/null '
                f"|| {_refuse(f'{folder} differs from the {old} release; left as it is')}"
            ),
            'mv "$d" "$t"/replaced',
        ]
    else:
        existing = [_refuse(f"{folder} names no release version; left as it is")]
    script = [
        "set -eo pipefail",
        f'd="$HOME"/{PROJECTS}/{STRAWBERRY_DJANGO_DIR}',
        'w="$HOME"/.cache/dsf-fleet-setup',
        f'mkdir -p "$w" "$HOME"/{PROJECTS}',
        't=$(mktemp -d "$w"/strawberry-django.XXXXXX)',
        "trap 'rm -rf \"$t\"' EXIT",
        fetch("new", pin),
        f'if [ -e "$d" ]; then {"; ".join(existing)}; fi',
        'mv "$t"/new "$d" || { [ ! -e "$t"/replaced ] || mv "$t"/replaced "$d"; exit 1; }',
    ]
    return ["; ".join(script)]


def filters_lines(pin: str, url: str = FILTERS_URL) -> list[str]:
    """Return the line cloning django-graphene-filters at tag ``pin``, or moving a clone to it.

    An absent clone is made with ``git clone --branch <pin>`` (detached at the tag). A
    folder already there is moved only when it is a clean clone of that origin, detached,
    and behind the tag (fetched first); anything else fails the line and is left as it is.
    """
    folder = f"~/{PROJECTS}/{FILTERS_DIR}"
    tag = shlex.quote(pin)
    peeled = shlex.quote(f"refs/tags/{pin}^{{commit}}")
    script = [
        "set -e",
        f'd="$HOME"/{PROJECTS}/{FILTERS_DIR}',
        f'mkdir -p "$HOME"/{PROJECTS}',
        f'if [ ! -e "$d" ]; then git clone --quiet --branch {tag} {shlex.quote(url)} "$d"; exit 0; fi',
        *_filters_guard(),
        (
            'if git -C "$d" symbolic-ref -q HEAD >/dev/null; then '
            f"{_refuse(f'{folder} is on a branch (a working checkout); left as it is')}; fi"
        ),
        f'git -C "$d" fetch --quiet origin tag {tag}',
        (
            f'git -C "$d" merge-base --is-ancestor HEAD {peeled} '
            f"|| {_refuse(f'{folder} is not behind {pin}; left as it is')}"
        ),
        f'git -C "$d" checkout --quiet --detach {peeled}',
    ]
    return ["; ".join(script)]


def graphene_django_lines(python: str = PYTHONS[-1]) -> list[str]:
    """Return the line running ``uv sync --frozen`` in a clean django-graphene-filters clone."""
    folder = f"~/{PROJECTS}/{FILTERS_DIR}"
    script = [
        "set -e",
        f'd="$HOME"/{PROJECTS}/{FILTERS_DIR}',
        f'[ -d "$d" ] || {_refuse(f"{folder} is missing")}',
        *_filters_guard(),
        'cd "$d"',
        f"env -u VIRTUAL_ENV -u UV_PROJECT_ENVIRONMENT uv sync --frozen --quiet --python {python}",
    ]
    return ["; ".join(script)]


# Strays (module docstring, "Strays").


@dataclasses.dataclass(frozen=True)
class Stray:
    """A folder or file the stray check names, and why."""

    path: Path
    why: str


#: The folders under ``~`` macOS guards with a privacy prompt: the stray walk never enters them
#: on a Mac, so neither ``verify`` nor the update timer ever asks for access.
MACOS_PRIVATE_FOLDERS = (
    "Desktop",
    "Documents",
    "Downloads",
    "Movies",
    "Music",
    "Pictures",
)


def pruned_folders(home: Path, system: str | None = None) -> frozenset[Path]:
    """Return the folders under ``home`` the stray walk never enters (module docstring).

    ``system`` (``platform.system()`` by default) adds :data:`MACOS_PRIVATE_FOLDERS` on a Mac.
    """
    private = MACOS_PRIVATE_FOLDERS if (system or platform.system()) == MACOS else ()
    return frozenset(
        home / relative
        for relative in (
            "Library",
            ".nvm",
            ".Trash",
            ".local/share/Trash",
            "snap",
            ".npm",
            ".cache/uv",
            *private,
        )
    )


def is_pruned(path: Path, fixed: frozenset[Path], checkout: Path) -> bool:
    """Return whether the stray walk leaves ``path`` out (``fixed``: :func:`pruned_folders`)."""
    if path.name in {".git", "node_modules"} or path in fixed:
        return True
    return path == checkout / ".work" or (path.name == "uv" and path.parent.name == ".cache")


def gitdir_of(path: Path) -> Path | None:
    """Return the folder a ``.git`` file's ``gitdir:`` line points to, else ``None``."""
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return None
    if not text.startswith("gitdir:"):
        return None
    pointed = Path(text[len("gitdir:") :].strip())
    return pointed if pointed.is_absolute() else path.parent / pointed


def is_this_repo(
    folder: Path,
    git: Git,
    roots: Callable[[], frozenset[str]],
    checkout: Path,
    gitdir: Path | None = None,
) -> bool:
    """Return whether ``folder`` is a repository of this repo (module docstring, "Strays").

    ``roots`` returns the ``checkout``'s root commits (asked only when needed); ``gitdir`` is
    where the folder's ``.git`` file points, when it is one: into the checkout's own git
    folder is this repo whatever git says (a worktree whose metadata is gone).
    """
    if gitdir is not None and gitdir.resolve().is_relative_to((checkout / ".git").resolve()):
        return True
    _, origin = git(folder, ["config", "--get", "remote.origin.url"])
    if THIS_ORIGIN.search(origin):
        return True
    code, found = git(folder, ["rev-list", "--max-parents=0", "HEAD"])
    return code == 0 and bool(set(found.split()) & roots())


def _repository_kind(here: Path, folders: Sequence[str], files: Sequence[str]) -> str:
    """Return what kind of repository the walked folder ``here`` is (``""``: none)."""
    if ".git" in folders:
        return "a clone"
    if ".git" in files:
        return "a worktree" if gitdir_of(here / ".git") is not None else ""
    return "a bare clone" if "HEAD" in files and {"objects", "refs"} <= set(folders) else ""


def _holds_this_folder(names: Iterable[str]) -> bool:
    """Return whether any of an archive's member ``names`` lies in one of :data:`THIS_FOLDERS`."""
    return any(not THIS_FOLDERS.isdisjoint(name.split("/")) for name in names)


def holds_repo_files(path: Path) -> bool:
    """Return whether ``path`` is an archive or a patch of this repo's files.

    Read by its suffix, names only, nothing unpacked. One that is larger than
    :data:`MAX_READ_BYTES`, unreadable or not what its suffix says is none.
    """
    name = path.name.lower()
    try:
        if not name.endswith((*TAR_SUFFIXES, *PATCH_SUFFIXES, ".zip")):
            return False
        if path.stat().st_size > MAX_READ_BYTES:
            return False
        if name.endswith(".zip"):
            with zipfile.ZipFile(path) as archive:
                return _holds_this_folder(archive.namelist())
        if name.endswith(TAR_SUFFIXES):
            with tarfile.open(path) as archive:
                return _holds_this_folder(member.name for member in archive)
        with path.open("rb") as patch:
            return any(THIS_PATCH_LINE.match(line) for line in patch)
    except (
        OSError,
        EOFError,
        ValueError,
        tarfile.TarError,
        zipfile.BadZipFile,
        zlib.error,
    ):
        return False


def _kept_in(top: Path, fixed: frozenset[Path], checkout: Path) -> Path | None:
    """Return the first path under ``top`` that keeps this repo's files, ``None`` when none does.

    A git repository, ``top`` itself included, is not entered, nor is a dot folder, an installed
    ``site-packages`` or a folder the stray walk leaves out (:func:`is_pruned`).
    """
    if not top.is_dir():
        return top if holds_repo_files(top) else None
    for folder, folders, files in os.walk(top):
        here = Path(folder)
        if ".git" in folders or ".git" in files:
            folders[:] = []
            continue
        for name in sorted(folders):
            if name == PACKAGE:
                return here / name
        for name in sorted(files):
            if holds_repo_files(here / name):
                return here / name
        folders[:] = [
            name
            for name in folders
            if not name.startswith(".")
            and name != "site-packages"
            and not is_pruned(here / name, fixed, checkout)
        ]
    return None


def leftovers(home: Path, checkout: Path) -> dict[Path, str]:
    """Return each entry of ``home`` and its ``projects`` keeping this repo's files, with why.

    The module docstring's "Strays" states the rule. The entries :data:`PROJECT_ENTRIES` names
    and a git repository are never one.
    """
    fixed = pruned_folders(home)
    projects = home / PROJECTS
    entries = [entry for entry in home.iterdir() if entry != projects]
    if projects.is_dir():
        entries += [entry for entry in projects.iterdir() if entry.name not in PROJECT_ENTRIES]
    found: dict[Path, str] = {}
    for entry in entries:
        if entry.name.startswith(".") or entry in {*fixed, checkout} or (entry / ".git").exists():
            continue
        if THIS_NAME.search(entry.name):
            found[entry] = f"named for this repo; {KEEP_IN_WORK}"
            continue
        kept = _kept_in(entry, fixed, checkout)
        if kept is not None:
            where = "" if kept == entry else f" ({kept.relative_to(entry).as_posix()})"
            found[entry] = f"keeps this repo's files{where}; {KEEP_IN_WORK}"
    return found


def strays(
    home: Path,
    checkout: Path,
    git: Git,
    *,
    other_projects: bool,
) -> list[Stray]:
    """Return every stray under ``home`` (module docstring, "Strays"), by path; read-only.

    ``checkout`` is this machine's checkout; ``other_projects`` lets ``~/projects`` hold
    entries beyond :data:`PROJECT_ENTRIES`.
    """
    found: dict[Path, list[str]] = {}
    fixed = pruned_folders(home)
    known: list[frozenset[str]] = []

    def roots() -> frozenset[str]:
        if not known:
            code, out = git(checkout, ["rev-list", "--max-parents=0", "HEAD"])
            known.append(frozenset(out.split()) if code == 0 else frozenset())
        return known[0]

    for top, folders, files in os.walk(home):
        here = Path(top)
        kind = _repository_kind(here, folders, files)
        if kind == "a bare clone":
            folders[:] = []
        gitdir = gitdir_of(here / ".git") if kind == "a worktree" else None
        if kind and here != checkout and is_this_repo(here, git, roots, checkout, gitdir):
            found.setdefault(here, []).append(f"{kind} of this repo")
        folders[:] = [name for name in folders if not is_pruned(here / name, fixed, checkout)]
    projects = home / PROJECTS
    if not other_projects and projects.is_dir():
        for entry in sorted(projects.iterdir()):
            if entry.name not in PROJECT_ENTRIES:
                found.setdefault(entry, []).append(f"no entry ~/{PROJECTS} holds")
    for entry, why in leftovers(home, checkout).items():
        if entry not in found:
            found[entry] = [why]
    return [Stray(path, "; ".join(why)) for path, why in sorted(found.items())]


def home_relative(path: Path, home: Path) -> str:
    """Return ``path`` as ``~/<relative>`` under ``home`` (no account in a report), else as is."""
    try:
        return f"~/{path.relative_to(home).as_posix()}"
    except ValueError:
        return str(path)


def other_projects_allowed(name: str, path: Path = MACHINES_FILE) -> bool:
    """Return whether the machine list's row named ``name`` sets ``other_projects`` true."""
    document = _loads(path.read_text(encoding="utf-8"))
    rows = document.get("machines") if _is_object(document) else None
    for entry in rows if _is_list(rows) else []:
        if _is_object(entry) and entry.get("name") == name:
            return entry.get(OTHER_PROJECTS) is True
    return False


def _check_packages(_box: Box) -> str | None:
    return missing(pkg for command, pkg in APT_PACKAGES.items() if shutil.which(command) is None)


def _lines_packages(_box: Box) -> list[str]:
    packages = " ".join(APT_PACKAGES.values())
    return ["apt-get update", f"DEBIAN_FRONTEND=noninteractive apt-get install -y {packages}"]


def _check_linger(box: Box) -> str | None:
    code, out = run_quiet(
        [
            "loginctl",
            "show-user",
            box.user,
            "-p",
            "Linger",
        ],
        box,
    )
    return None if code == 0 and out == "Linger=yes" else "user lingering off"


def _lines_linger(box: Box) -> list[str]:
    return [f"loginctl enable-linger {shlex.quote(box.user)}"]


def _check_uv(box: Box) -> str | None:
    return None if (box.bin / "uv").exists() else "uv"


def _lines_uv(_box: Box) -> list[str]:
    return uv_lines(pinned("uv"))


def _check_pythons(box: Box) -> str | None:
    uv = str(box.bin / "uv")
    absent = [
        v
        for v in PYTHONS
        if run_quiet(
            [
                uv,
                "python",
                "find",
                "--managed-python",
                v,
            ],
            box,
        )[0]
    ]
    if not (box.bin / "python3").exists():
        absent.append(f"python3 -> {PYTHONS[-1]}")
    return missing(absent)


def _lines_pythons(_box: Box) -> list[str]:
    # ``--default`` takes one version, so the default goes in a call of its own.
    return [
        f"uv python install {' '.join(PYTHONS[:-1])}",
        f"uv python install {PYTHONS[-1]} --default --preview-features python-install-default",
    ]


def _check_direnv_hook(box: Box) -> str | None:
    bashrc = box.home / ".bashrc"
    text = bashrc.read_text(encoding="utf-8") if bashrc.exists() else ""
    return None if DIRENV_HOOK in text else "direnv hook in ~/.bashrc"


def _lines_direnv_hook(_box: Box) -> list[str]:
    return [f"printf '\\n%s\\n' {shlex.quote(DIRENV_HOOK)} >> ~/.bashrc"]


def _check_node(box: Box) -> str | None:
    code, _ = run_quiet(["bash", "-c", nvm("nvm which default")], box)
    return None if code == 0 else "nvm with a default node"


def _lines_node(_box: Box) -> list[str]:
    return [*nvm_lines(pinned("nvm")), *node_lines(pinned("node"))]


def _check_codex(box: Box) -> str | None:
    code, _ = run_quiet(["bash", "-c", under_default('[ -x "$NVM_BIN/codex" ]')], box)
    return None if code == 0 else "codex"


def _lines_codex(_box: Box) -> list[str]:
    return npm_global_lines("@openai/codex", pinned("codex"))


def _check_claude(box: Box) -> str | None:
    return None if (box.bin / "claude").exists() else "claude"


def _lines_claude(_box: Box) -> list[str]:
    return claude_lines(pinned("claude"))


def _check_pre_commit(box: Box) -> str | None:
    return None if (box.bin / "pre-commit").exists() else "pre-commit"


def _lines_pre_commit(_box: Box) -> list[str]:
    return pre_commit_lines(pinned("pre-commit"))


def _check_ssh_key(box: Box) -> str | None:
    return None if (box.home / ".ssh" / "id_ed25519.pub").exists() else "~/.ssh/id_ed25519"


def _lines_ssh_key(_box: Box) -> list[str]:
    # No passphrase: fleet ssh runs in batch mode, where no prompt can be answered.
    return ['ssh-keygen -q -t ed25519 -N "" -C "$USER@$(hostname)" -f ~/.ssh/id_ed25519']


def _check_checkout(box: Box) -> str | None:
    return None if (box.repo / ".git").is_dir() else f"checkout at {REPO}"


def _lines_checkout(box: Box) -> list[str]:
    return [
        "mkdir -p ~/projects",
        f"git clone {shlex.quote(box.repo_url)} {shlex.quote(str(box.repo))}",
    ]


def _check_python_version(box: Box) -> str | None:
    return None if (box.repo / ".python-version").exists() else ".python-version"


def _lines_python_version(box: Box) -> list[str]:
    target = shlex.quote(str(box.repo / ".python-version"))
    return [f"printf '%s\\n' {shlex.quote(box.python_version)} > {target}"]


def _check_venv(box: Box) -> str | None:
    return None if (box.repo / ".venv" / "bin" / "python").exists() else "checkout .venv"


def _lines_venv(box: Box) -> list[str]:
    return [f"cd {shlex.quote(str(box.repo))} && uv sync --frozen"]


def _check_hook(box: Box) -> str | None:
    hook = box.repo / ".git" / "hooks" / "pre-commit"
    return None if hook.exists() else "pre-commit hook in the checkout"


def _lines_hook(box: Box) -> list[str]:
    return [f"cd {shlex.quote(str(box.repo))} && pre-commit install"]


def _check_direnv_allow(box: Box) -> str | None:
    code, _ = run_quiet(
        [
            "direnv",
            "exec",
            str(box.repo),
            "true",
        ],
        box,
        cwd=box.home,
    )
    return None if code == 0 else "direnv allow in the checkout"


def _lines_direnv_allow(box: Box) -> list[str]:
    return [f"direnv allow {shlex.quote(str(box.repo))}"]


def _check_strawberry_django(box: Box) -> str | None:
    pin = pinned("strawberry-django")
    folder = f"~/{PROJECTS}/{STRAWBERRY_DJANGO_DIR}"
    if not (box.home / PROJECTS / STRAWBERRY_DJANGO_DIR).exists():
        return folder
    have = strawberry_django_version(box.home)
    if have and numbers(have) == numbers(pin):
        return None
    return f"{folder} at {have or 'no release'}, not {pin}"


def _lines_strawberry_django(box: Box) -> list[str]:
    return strawberry_django_lines(
        pinned("strawberry-django"),
        strawberry_django_version(box.home),
    )


def _check_filters(box: Box) -> str | None:
    status, detail = filters_status(box.home, pinned(FILTERS_DIR), box_git(box))
    if status in PRESENT:
        return None
    return f"~/{PROJECTS}/{FILTERS_DIR} {status}{f': {detail}' if detail else ''}"


def _lines_filters(_box: Box) -> list[str]:
    return filters_lines(pinned(FILTERS_DIR))


def _check_graphene_django(box: Box) -> str | None:
    pin = pinned("graphene-django")
    have = graphene_django_version(box.home)
    if have and numbers(have) == numbers(pin):
        return None
    return f"graphene-django {have or 'absent'} in ~/{PROJECTS}/{FILTERS_DIR}/.venv, not {pin}"


def _lines_graphene_django(_box: Box) -> list[str]:
    return graphene_django_lines()


def _check_logins(box: Box) -> str | None:
    # Existence only: a credential file is never opened.
    files = {
        "Claude Code": box.home / ".claude" / ".credentials.json",
        "Codex": box.home / ".codex" / "auth.json",
    }
    return missing(name for name, path in files.items() if not path.exists())


def _lines_logins(_box: Box) -> list[str]:
    return ["claude    # log in once, then /exit", "codex login"]


def _check_timer(box: Box) -> str | None:
    code, _ = run_quiet(
        [
            "systemctl",
            "--user",
            "is-enabled",
            TIMER_UNIT,
        ],
        box,
    )
    return None if code == 0 else TIMER_UNIT


def _lines_timer(box: Box) -> list[str]:
    repo = shlex.quote(str(box.repo))
    return [f"cd {repo} && uv run python docs/fleet/scripts/fleet_sync.py schedule --install"]


def block(mark: str, body: str) -> str:
    """Return ``body`` between the ``# >>> mark >>>`` and ``# <<< mark <<<`` lines."""
    return f"# >>> {mark} >>>\n{body.rstrip()}\n# <<< {mark} <<<\n"


def with_block(
    text: str,
    mark: str,
    body: str,
    *,
    top: bool,
) -> str:
    """Return ``text`` holding exactly one ``mark`` block with ``body``, at the top or the end."""
    wanted = block(mark, body)
    pattern = re.compile(
        rf"# >>> {re.escape(mark)} >>>\n.*?# <<< {re.escape(mark)} <<<\n",
        re.DOTALL,
    )
    if top:  # above an interactive guard: always first, wherever an older copy sits
        rest = pattern.sub("", text).lstrip("\n")
        return wanted + ("\n" + rest if rest else "")
    if pattern.search(text):
        return pattern.sub(lambda _match: wanted, text, count=1)
    return text + ("" if not text or text.endswith("\n") else "\n") + "\n" + wanted


def startup_file(home: Path, system: str) -> Path:
    """Return the file the login shell reads for every shell, a non-interactive ssh one included.

    macOS's zsh reads ``~/.zshenv`` for every shell; Linux's bash reads ``~/.bashrc`` for a
    command ssh runs, so the block goes above Ubuntu's interactive-only guard there.
    """
    return home / (".zshenv" if system == MACOS else ".bashrc")


def _read_text(path: Path) -> str | None:
    return path.read_text(encoding="utf-8") if path.exists() else None


def wanted_startup(text: str) -> str:
    """Return a startup file's ``text`` with the PATH block first and nowhere else."""
    return with_block(text, PATH_MARK, PATH_BLOCK_FILE.read_text(encoding="utf-8"), top=True)


def check_path_block(home: Path, system: str) -> str | None:
    """Return ``None`` when the startup file starts with the PATH block, else what is missing."""
    target = startup_file(home, system)
    wanted = block(PATH_MARK, PATH_BLOCK_FILE.read_text(encoding="utf-8"))
    current = _read_text(target) or ""
    return None if current.startswith(wanted) else f"PATH block at the top of ~/{target.name}"


def write_path_block(home: Path, system: str, stamp: int) -> Path | None:
    """Put the PATH block first in the startup file; return the backup made, if any.

    A file that already reads as wanted is left alone; an existing file is copied to
    ``<name>.bak-<stamp>`` first; the new text replaces the file in one rename.
    """
    target = startup_file(home, system)
    current = _read_text(target)
    wanted = wanted_startup(current or "")
    if current == wanted:
        return None
    backup = None
    temporary = target.with_name(f"{target.name}.dsf-tmp")
    _ = temporary.write_text(wanted, encoding="utf-8")
    if current is None:
        temporary.chmod(0o644)
    else:
        backup = target.with_name(f"{target.name}.bak-{stamp}")
        _ = shutil.copy2(target, backup)
        shutil.copymode(target, temporary)
    _ = temporary.replace(target)
    return backup


def path_block_lines() -> list[str]:
    """Return the shell line running this file's ``box write-path-block`` with this Python."""
    here = shlex.quote(str(Path(__file__).resolve()))
    return [f"{shlex.quote(sys.executable)} {here} box write-path-block"]


def _check_path_block(box: Box) -> str | None:
    return check_path_block(box.home, box.system)


def _lines_path_block(_box: Box) -> list[str]:
    return path_block_lines()


STEPS: tuple[Step, ...] = (
    Step("packages", "sudo", "apt packages", _check_packages, _lines_packages),
    Step("linger", "sudo", "user lingering", _check_linger, _lines_linger),
    Step("uv", "user", "uv in ~/.local/bin", _check_uv, _lines_uv),
    Step("pythons", "user", "CPython builds via uv", _check_pythons, _lines_pythons),
    Step("direnv-hook", "user", "direnv in bash", _check_direnv_hook, _lines_direnv_hook),
    Step("node", "user", "node LTS via nvm", _check_node, _lines_node),
    Step("codex", "user", "Codex CLI", _check_codex, _lines_codex),
    Step("claude", "user", "Claude Code CLI", _check_claude, _lines_claude),
    Step("pre-commit", "user", "pre-commit uv tool", _check_pre_commit, _lines_pre_commit),
    Step(
        "path-block",
        "user",
        "PATH block for ssh commands",
        _check_path_block,
        _lines_path_block,
        (LINUX, MACOS),
    ),
    Step("ssh-key", "keys", "this box's ssh key", _check_ssh_key, _lines_ssh_key),
    Step("checkout", "user", "the checkout", _check_checkout, _lines_checkout),
    Step(
        "python-version",
        "user",
        ".python-version",
        _check_python_version,
        _lines_python_version,
    ),
    Step("venv", "user", "uv sync --frozen", _check_venv, _lines_venv),
    Step("hook", "user", "pre-commit install", _check_hook, _lines_hook),
    Step("direnv-allow", "user", "direnv allow", _check_direnv_allow, _lines_direnv_allow),
    Step(
        "strawberry-django",
        "user",
        "strawberry-django reference source",
        _check_strawberry_django,
        _lines_strawberry_django,
        (LINUX, MACOS),
    ),
    Step(
        FILTERS_DIR,
        "user",
        "django-graphene-filters reference clone",
        _check_filters,
        _lines_filters,
        (LINUX, MACOS),
    ),
    Step(
        "graphene-django",
        "user",
        "graphene-django in that clone's .venv",
        _check_graphene_django,
        _lines_graphene_django,
        (LINUX, MACOS),
    ),
    Step("logins", "hand", "agent CLI logins", _check_logins, _lines_logins),
    Step("timer", "hand", "save-sync timer", _check_timer, _lines_timer),
)


def select(only: Sequence[str], skip: Sequence[str], system: str) -> list[Step]:
    """Return the ``system`` steps ``only`` names (all when empty), less the kinds ``skip`` names."""
    keys = {step.key for step in STEPS}
    unknown = [key for key in only if key not in keys]
    unknown += [kind for kind in skip if kind not in KINDS]
    if unknown:
        msg = f"unknown step or kind: {', '.join(unknown)}"
        raise ValueError(msg)
    elsewhere = [step.key for step in STEPS if step.key in only and system not in step.systems]
    if elsewhere:
        msg = f"not a {system} step: {', '.join(elsewhere)}"
        raise ValueError(msg)
    return [
        step
        for step in STEPS
        if system in step.systems and (not only or step.key in only) and step.kind not in skip
    ]


def check(box: Box, steps: Sequence[Step]) -> list[tuple[Step, str | None]]:
    """Return each step with what it is missing (``None`` when done)."""
    return [(step, step.check(box)) for step in steps]


def report(results: Sequence[tuple[Step, str | None]]) -> list[str]:
    """Return one line per step: ``ok`` or ``missing``, its kind, key and what is missing."""
    width = max((len(step.key) for step, _ in results), default=0)
    lines: list[str] = []
    for step, gap in results:
        state = "ok     " if gap is None else "missing"
        tail = "" if gap is None else f"  {gap}"
        lines.append(f"{state} {step.kind:<4} {step.key:<{width}}{tail}".rstrip())
    return lines


def run_lines(lines: Sequence[str], box: Box, *, sudo: bool = False) -> int:
    """Run ``lines`` as one ``bash -c`` (``sudo sh -c`` for root); return its exit code."""
    script = " && ".join(f"( {line} )" for line in lines)
    argv = (
        [
            "sudo",
            "sh",
            "-c",
            script,
        ]
        if sudo
        else ["bash", "-c", script]
    )
    print(f"+ {script}", flush=True)
    try:
        return subprocess.run(argv, check=False, cwd=box.home, env=box_env(box)).returncode
    except OSError as error:
        print(f"fleet_setup: {error}", file=sys.stderr)
        return 127


def install(box: Box, steps: Sequence[Step]) -> int:
    """Run every step whose check fails, ``sudo`` ones first in one call; stop at a failure."""
    gaps = check(box, steps)
    root = [step for step, gap in gaps if gap is not None and step.kind == "sudo"]
    if root:
        print(f"== sudo: {', '.join(step.key for step in root)}", flush=True)
        if run_lines([line for step in root for line in step.lines(box)], box, sudo=True):
            return 1
    for step, gap in gaps:
        if gap is None or step.kind == "sudo":
            continue
        if step.kind == "hand":
            print(f"== {step.key}: by hand ({gap}):")
            print("\n".join(f"   {line}" for line in step.lines(box)))
            continue
        print(f"== {step.key}: {step.title}", flush=True)
        if run_lines(step.lines(box), box) or step.check(box) is not None:
            print(f"fleet_setup: step {step.key} failed; rerun after fixing it", file=sys.stderr)
            return 1
    left = [step.key for step, gap in check(box, steps) if gap is not None]
    print("done" if not left else f"done except: {', '.join(left)}")
    return 0


# The fleet side: run in a checkout on a machine already in the fleet.


def machine_names(path: Path = MACHINES_FILE) -> list[str]:
    """Return the ``name`` of every row in the machine list."""
    document = _loads(path.read_text(encoding="utf-8"))
    rows = document.get("machines") if _is_object(document) else None
    names: list[str] = []
    for entry in rows if _is_list(rows) else []:
        name = entry.get("name") if _is_object(entry) else None
        if isinstance(name, str):
            names.append(name)
    return names


def this_name(names: Sequence[str]) -> str:
    """Return this machine's fleet name (``DSF_MACHINE_ID``, else its local hostname)."""
    raw = os.environ.get("DSF_MACHINE_ID", "")
    if not raw and sys.platform == "darwin":
        completed = subprocess.run(
            ["scutil", "--get", "LocalHostName"],
            capture_output=True,
            text=True,
            check=False,
        )
        raw = completed.stdout.strip()
    raw = raw or socket.gethostname().split(".")[0]
    return next((name for name in names if name.casefold() == raw.casefold()), raw)


def on(
    host: str | None,
    command: str,
    *,
    tty: bool = False,
    stdin: str | None = None,
    stderr: bool = True,
) -> tuple[int, str]:
    """Run ``command`` here (``host`` ``None``) or on ``host`` over ssh; return code and output.

    The output is stdout then stderr; with ``stderr`` false, stdout alone (an answer to use as
    a value, which a warning must not join).
    """
    if host is None:
        argv = ["bash", "-c", command]
    else:
        argv = [
            "ssh",
            *(("-t",) if tty else SSH_OPTIONS),
            host,
            command,
        ]
    if tty:
        return subprocess.run(argv, check=False).returncode, ""
    try:
        completed = subprocess.run(
            argv,
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return 255, str(error)
    out = completed.stdout + (completed.stderr if stderr else "")
    return completed.returncode, out.strip()


def reachable(host: str) -> bool:
    """Return whether ``ssh -o BatchMode=yes <host> true`` works from here."""
    return on(host, "true")[0] == 0


def box_command(action: str, extra: Sequence[str] = (), *, root: str = REMOTE_ROOT) -> str:
    """Return the shell line running the ``box`` command of the copy of this file in ``root``."""
    words = " ".join(shlex.quote(word) for word in extra)
    return f"python3 {root}/fleet_setup.py box {action} {words}".rstrip()


def push_self(host: str, root: str = REMOTE_ROOT) -> int:
    """Copy each of :data:`PUSHED` under ``root`` on ``host``; return ssh's worst code."""
    worst = 0
    for source, relative in PUSHED:
        remote = f"{root}/{relative}"
        folder = remote.rsplit("/", 1)[0]
        line = f"mkdir -p {folder} && cat > {remote}"
        worst = max(worst, on(host, line, stdin=source.read_text(encoding="utf-8"))[0])
    return worst


def https_url(url: str) -> str:
    """Return a GitHub ``git@`` remote as its https URL (a box clones without a key)."""
    prefix = "git@github.com:"
    return "https://github.com/" + url[len(prefix) :] if url.startswith(prefix) else url


def origin_url() -> str:
    """Return this checkout's ``origin`` as an https URL, else :data:`REPO_URL`."""
    completed = subprocess.run(
        [
            "git",
            "-C",
            str(ROOT),
            "remote",
            "get-url",
            "origin",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return https_url(completed.stdout.strip()) or REPO_URL


def local_python_version() -> str:
    """Return this checkout's ``.python-version``, else the newest of :data:`PYTHONS`."""
    pinned = ROOT / ".python-version"
    return pinned.read_text(encoding="utf-8").strip() if pinned.exists() else PYTHONS[-1]


def system_of(host: str) -> str:
    """Return ``host``'s :data:`LINUX` (Ubuntu only) or :data:`MACOS`, else what it is."""
    code, system = on(host, "uname -s")
    if code or system != LINUX:
        return system if code == 0 else ""
    code, release = on(host, ". /etc/os-release 2>/dev/null && echo $ID")
    return LINUX if code == 0 and release == "ubuntu" else f"{LINUX} {release}".rstrip()


def check_from_temporary(host: str, options: Sequence[str]) -> int:
    """Run ``box check`` on ``host`` from a temporary folder there, removed again afterwards."""
    code, root = on(host, "mktemp -d", stderr=False)
    if code or not root.startswith("/"):
        print(f"fleet_setup: could not make a temporary folder on {host}", file=sys.stderr)
        return 2
    root = shlex.quote(root)
    try:
        if push_self(host, root):
            print(f"fleet_setup: could not copy this script to {host}", file=sys.stderr)
            return 2
        code, out = on(host, box_command("check", options, root=root))
    finally:
        _ = on(host, f"rm -rf {root}")
    print(out)
    return code


def add(host: str, *, dry: bool, skip: Sequence[str]) -> int:
    """Run ``box check`` (``dry``, leaving nothing behind) or ``box install`` on ``host``."""
    if not reachable(host):
        print(
            f"fleet_setup: ssh -o BatchMode=yes {host} true fails from here; "
            f"see docs/fleet/SETUP.md 'Before the script' (ssh-copy-id {host})",
            file=sys.stderr,
        )
        return 2
    system = system_of(host)
    if system not in (LINUX, MACOS):
        print(
            f"fleet_setup: {host} is neither Ubuntu nor macOS ({system or 'unknown'})",
            file=sys.stderr,
        )
        return 2
    options = [
        "--repo-url",
        origin_url(),
        "--python-version",
        local_python_version(),
    ]
    options += [f"--skip={','.join(skip)}"] if skip else []
    if dry:
        return check_from_temporary(host, options)
    if push_self(host):
        print(f"fleet_setup: could not copy this script to {host}", file=sys.stderr)
        return 2
    return on(host, box_command("install", options), tty=True)[0]


def account(host: str) -> str:
    """Return the account ``ssh -G <host>`` logs in as from here ('' when it names none)."""
    code, out = on(None, f"ssh -G {shlex.quote(host)}")
    users = [line[5:] for line in out.splitlines() if line.startswith("user ")]
    return users[0] if code == 0 and users else ""


def mesh(names: Sequence[str], *, dry: bool) -> int:
    """Make every ordered pair of ``names`` reach the other over batch-mode ssh."""
    me = this_name(names)
    where = {name: (None if name == me else name) for name in names}
    up = [name for name in names if name == me or reachable(name)]
    for name in names:
        if name not in up:
            print(f"skipped {name}: unreached from {me}")
    accounts = {name: getpass.getuser() if name == me else account(name) for name in up}
    failed = 0
    for a in up:
        for b in up:
            if a == b:
                continue
            probe = f"ssh {' '.join(SSH_OPTIONS)} {shlex.quote(b)} true"
            if on(where[a], probe)[0] == 0:
                print(f"ok      {a} -> {b}")
            elif dry:
                print(f"missing {a} -> {b}")
                failed += 1
            elif link(where[a], b, where[b], accounts[b]) and on(where[a], probe)[0] == 0:
                print(f"fixed   {a} -> {b}")
            else:
                print(f"failed  {a} -> {b}")
                failed += 1
    return 1 if failed else 0


def link(
    a: str | None,
    b_name: str,
    b: str | None,
    b_account: str,
) -> bool:
    """Give ``a`` a key, a ``Host b`` block, its key in ``b``'s list and ``b``'s host key."""
    keygen = 'test -f ~/.ssh/id_ed25519.pub || ssh-keygen -q -t ed25519 -N "" -f ~/.ssh/id_ed25519'
    if on(a, keygen)[0]:
        return False
    code, key = on(a, "cat ~/.ssh/id_ed25519.pub", stderr=False)
    if code or not PUBLIC_KEY.fullmatch(key):
        print(
            f"fleet_setup: {a or 'this machine'}'s ~/.ssh/id_ed25519.pub did not read as "
            "one ssh-ed25519 public key",
            file=sys.stderr,
        )
        return False
    quoted = shlex.quote(b_name)
    code, resolved = on(a, f"ssh -G {quoted} | sed -n 's/^user //p'", stderr=False)
    if code == 0 and b_account and resolved != b_account:
        block = shlex.quote(f"Host {b_name}\n  User {b_account}\n")
        line = (
            f"mkdir -p ~/.ssh && printf '%s' {block} >> ~/.ssh/config && chmod 600 ~/.ssh/config"
        )
        if on(a, line)[0]:
            return False
    k = shlex.quote(key)
    grant = (
        "mkdir -p ~/.ssh && touch ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys && "
        f"(grep -qxF {k} ~/.ssh/authorized_keys || printf '%s\\n' {k} >> ~/.ssh/authorized_keys)"
    )
    if on(b, grant)[0]:
        return False
    accept = f"ssh -o StrictHostKeyChecking=accept-new -o BatchMode=yes {quoted} true"
    return on(a, accept)[0] == 0


def suggest_row(name: str, cores: int, mem_kib: int) -> dict[str, object]:
    """Return a ``machines.json`` row for a Linux box with ``cores`` and ``mem_kib``."""
    gib = mem_kib / 1024 / 1024

    def share(memory_scale: float) -> float:
        return round(max(0.1, min(1.0, cores / 6, gib / memory_scale)), 1)

    small = gib < 16
    return {
        "name": name,
        "ssh": name,
        "os": "linux",
        "repo": REPO,
        "weight": {"light": share(16), "heavy": share(32)},
        "floors": {
            "light": {
                "min_mem_available_gib": 2 if small else 4,
                "min_disk_free_gib": 6,
                "max_psi_memory_full_avg10": 5,
            },
            "heavy": {
                "min_mem_available_gib": 3 if small else 8,
                "min_disk_free_gib": 12,
                "max_psi_memory_full_avg10": 5,
            },
        },
        "aliases": [],
    }


def row(host: str) -> int:
    """Print a ``machines.json`` row for ``host`` from its measured cores and memory."""
    code, out = on(host, FACTS)
    values = out.split()
    if code or len(values) != 2 or not all(value.isdigit() for value in values):
        print(f"fleet_setup: could not read {host}'s cores and memory: {out}", file=sys.stderr)
        return 2
    print(json.dumps(suggest_row(host, int(values[0]), int(values[1])), indent=2))
    return 0


def tools_command() -> str:
    """Return the line ``verify`` runs over plain ``ssh <host>``: ``command -v`` each tool."""
    return f"command -v {' '.join(SSH_TOOLS)}"


def missing_tools(output: str) -> list[str]:
    """Return each of :data:`SSH_TOOLS` no line of ``command -v``'s ``output`` names."""
    found = {line.strip().rsplit("/", 1)[-1] for line in output.splitlines()}
    return [tool for tool in SSH_TOOLS if tool not in found]


def check_tools(host: str) -> int:
    """Print whether a non-interactive ``ssh <host>`` finds every tool; return 0 when it does."""
    command = tools_command()
    print(f"== {host}: {command}", flush=True)
    _, out = on(host, command)
    print(out)
    absent = missing_tools(out)
    print("ok      every tool on PATH" if not absent else f"missing {', '.join(absent)}")
    return 1 if absent else 0


def print_strays(box: Box, machines_file: Path = MACHINES_FILE) -> int:
    """Print this box's strays (module docstring, "Strays"); return 1 when there are any.

    The machine list is the checkout's (``box strays`` runs in it, as ``verify`` calls it).
    """
    allowed = other_projects_allowed(this_name(machine_names(machines_file)), machines_file)
    found = strays(box.home, box.repo, box_git(box), other_projects=allowed)
    for stray in found:
        print(f"stray   {home_relative(stray.path, box.home)}  {stray.why}")
    if not found:
        print("ok      no strays")
    return 1 if found else 0


def verify(host: str) -> int:
    """Run the sync and stop statuses, ``host``'s ``fleet_update.py check``, then the tools."""
    here = shlex.quote(str(ROOT))
    checks = [
        ("here", None, f"cd {here} && uv run python docs/fleet/scripts/fleet_sync.py status"),
        (host, host, f"cd {REPO} && .venv/bin/python docs/fleet/scripts/fleet_sync.py status"),
        ("here", None, f"cd {here} && python3 docs/fleet/scripts/fleet_stop.py status"),
        (host, host, f"cd {REPO} && .venv/bin/python {UPDATE_SCRIPT} check"),
        (host, host, f"cd {REPO} && python3 {SETUP_SCRIPT} box strays"),
    ]
    worst = 0
    for label, where, command in checks:
        print(f"== {label}: {command}", flush=True)
        code, out = on(where, command)
        print(out)
        worst = max(worst, code)
    return max(worst, check_tools(host))


def _csv(text: str) -> list[str]:
    return [part for part in text.split(",") if part]


class _Args(argparse.Namespace):
    """The parsed command line, typed."""

    command: str
    action: str
    host: str
    check: bool
    only: str
    skip: str
    add: list[str]
    repo_url: str
    python_version: str


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command; exit 0 on success, 1 on a missing step or pair, 2 on bad setup."""
    parser = argparse.ArgumentParser(description="Set up a new fleet machine.")
    sub = parser.add_subparsers(dest="command", required=True)
    box_parser = sub.add_parser("box", help="run on the new machine itself")
    _ = box_parser.add_argument(
        "action",
        choices=[
            "check",
            "install",
            "write-path-block",
            "strays",
        ],
    )
    _ = box_parser.add_argument("--only", default="", help="comma-separated step keys")
    _ = box_parser.add_argument("--skip", default="", help="comma-separated kinds")
    _ = box_parser.add_argument("--repo-url", default=REPO_URL)
    _ = box_parser.add_argument("--python-version", default=PYTHONS[-1])
    add_parser = sub.add_parser("add", help="set up <host> from this fleet machine")
    _ = add_parser.add_argument("host")
    _ = add_parser.add_argument("--check", action="store_true", help="report only")
    _ = add_parser.add_argument("--skip", default="", help="comma-separated kinds")
    mesh_parser = sub.add_parser("mesh", help="ssh both ways between every pair")
    _ = mesh_parser.add_argument("--check", action="store_true", help="report only")
    _ = mesh_parser.add_argument("--add", action="append", default=[], help="an unlisted host")
    for name in ("row", "verify"):
        _ = sub.add_parser(name).add_argument("host")
    args = parser.parse_args(argv, namespace=_Args())
    if args.command == "box":
        box = Box.here(args.repo_url, args.python_version)
        try:
            steps = select(_csv(args.only), _csv(args.skip), box.system)
        except ValueError as error:
            parser.error(str(error))
        if args.action == "write-path-block":
            backup = write_path_block(box.home, box.system, int(time.time()))
            kept = f" (the old file kept as ~/{backup.name})" if backup else ""
            print(f"PATH block first in ~/{startup_file(box.home, box.system).name}{kept}")
            return 0 if check_path_block(box.home, box.system) is None else 1
        if args.action == "strays":
            return print_strays(box)
        if args.action == "check":
            results = check(box, steps)
            print("\n".join(report(results)))
            return 0 if all(gap is None for _, gap in results) else 1
        return install(box, steps)
    if args.command == "add":
        return add(args.host, dry=args.check, skip=_csv(args.skip))
    if args.command == "mesh":
        names = machine_names()
        return mesh([*names, *(host for host in args.add if host not in names)], dry=args.check)
    return row(args.host) if args.command == "row" else verify(args.host)


if __name__ == "__main__":
    sys.exit(main())
