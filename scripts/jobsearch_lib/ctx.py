"""Per-invocation context."""
from . import cv, db, paths


class Ctx(object):
    def __init__(self, workspace=None, registry_dir=None, offline=False, rates=None, mode=None):
        self.workspace = paths.resolve_workspace(workspace)
        self.registry_dir = paths.resolve_registry_dir(registry_dir)
        self.offline = bool(offline)
        self.rates = dict(rates or {})
        self.mode = mode
        self._conn = None
        db.set_local_tz(*self._profile_timezone())

    def _profile_timezone(self):
        try:
            tz = cv.load_profile(self.workspace).get("timezone")
            return (tz.get("name"), tz.get("utc_offset_hours")) if isinstance(tz, dict) else (None, None)
        except (OSError, ValueError, AttributeError):
            return None, None

    @property
    def state_dir(self):
        return paths.state_dir(self.workspace)

    @property
    def conn(self):
        if self._conn is None:
            self._conn = db.connect(paths.db_path(self.workspace))
        return self._conn

    def close(self):
        if self._conn is not None:
            self._conn.close()
            self._conn = None
