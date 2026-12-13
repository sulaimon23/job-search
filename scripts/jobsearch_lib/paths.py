"""Path and workspace resolution."""
import json
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


class UsageError(Exception):
    """Bad CLI input; maps to exit code 2."""


class ConfigError(UsageError, ValueError):
    """A JSON file that cannot be parsed. Also a ValueError, so callers that handle bad JSON themselves keep working."""


def load_json_file(path):
    with open(str(path), "r", encoding="utf-8") as fh:
        try:
            return json.load(fh)
        except ValueError as exc:  # JSONDecodeError, UnicodeDecodeError
            hint = ""
            if Path(path).parent.name == CONFIG_DIRNAME:
                hint = "; fix that line or run /job-search-setup to rebuild the file"
            raise ConfigError("cannot read %s: %s%s" % (path, exc, hint)) from exc


def resolve_workspace(flag=None):
    """--workspace flag > env JOB_SEARCH_WORKSPACE > current directory."""
    if flag:
        return Path(flag).expanduser().resolve()
    env = os.environ.get("JOB_SEARCH_WORKSPACE")
    if env:
        return Path(env).expanduser().resolve()
    return Path.cwd()


def resolve_registry_dir(flag=None):
    if flag:
        return Path(flag).expanduser().resolve()
    env = os.environ.get("JOB_SEARCH_REGISTRY_DIR")
    if env:
        return Path(env).expanduser().resolve()
    return REPO_ROOT / "registry"


def state_dir(workspace):
    d = Path(workspace) / ".job-search-state"
    (d / "logs").mkdir(parents=True, exist_ok=True)
    return d


def db_path(workspace):
    return state_dir(workspace) / "jobsearch.db"


CONFIG_DIRNAME = "job-search-config"
CVS_DIRNAME = "cvs"


def user_config_dir(workspace):
    return Path(workspace) / CONFIG_DIRNAME


def cvs_dir(workspace):
    d = Path(workspace) / CVS_DIRNAME
    d.mkdir(exist_ok=True)
    return d


def config_path(name, workspace=None):
    """User config ``<workspace>/job-search-config/<name>.json`` when present, else the repo's ``config/<name>.example.json``."""
    return config_resolve(name, workspace)[0]


def config_resolve(name, workspace=None):
    """Return (path, source) where source is "workspace" or "example"."""
    if workspace is not None:
        user = user_config_dir(workspace) / name
        if user.is_file():
            return user, "workspace"
    stem = name[:-5] if name.endswith(".json") else name
    return REPO_ROOT / "config" / (stem + ".example.json"), "example"
