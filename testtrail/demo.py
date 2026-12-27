"""Load the bundled before and after revisions."""

import hashlib
import json
from importlib.resources import files

from .model import Comparison, Snapshot, TreeEntry


def demo_comparison() -> Comparison:
    fixture = files("testtrail").joinpath("fixtures", "pier.json")
    ledger = json.loads(fixture.read_text(encoding="utf-8"))
    base = ledger["base"]
    head = base | ledger["head_overrides"]
    blobs = {}
    snapshots = []
    for label, sources in (("demo-base", base), ("demo-head", head)):
        entries = {}
        for path, source in sources.items():
            data = source.encode("utf-8")
            oid = hashlib.sha256(data).hexdigest()
            blobs[oid] = data
            entries[path] = TreeEntry("100644", oid, len(data))
        snapshots.append(Snapshot(label, entries))
    return Comparison(*snapshots, blobs)
