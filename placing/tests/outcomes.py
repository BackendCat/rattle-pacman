"""Compare on-disk results with the 8,076 rarch backup cases.

Row and rows from rarch tests/outcomes.py (MIT, BackendCat).
"""
from dataclasses import dataclass
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from placing import apply
from test_isolation import archive

@dataclass(frozen=True)
class Row:
    mode: str
    old_backup: bool
    new_backup: bool
    upgrade: bool
    exclude: bool
    old: str
    new: str
    disk: str
    pending: str
    saved: str

    def expected(self):
        # An independent reading of docs/files.md. The five positions are
        # the active file, .pacnew, .pacsave, .pacsave.1 and .pacsave.2.
        active, pending, saved = self.disk, self.pending, self.saved
        first, second = ("w" if saved else ""), ""
        transfer = self.mode in ("give", "receive")
        retained = self.upgrade or (self.mode == "same" and self.new_backup)
        late = self.mode == "receive" and not active
        remove = self.old and not retained and not transfer

        if remove:
            if active and self.old_backup and self.old != active:
                saved, first, second = active, saved, first
            active = ""

        if self.new and not self.exclude:
            if active and self.upgrade:
                pending = self.new
            elif active and self.new_backup:
                pending = ""
                known = self.mode == "same" and self.old_backup
                if active == self.new or (known and active == self.old):
                    active = self.new
                elif not known or self.old != self.new or self.pending:
                    pending = self.new
            else:
                active = self.new

        if late and active and not self.upgrade:
            if self.old_backup and self.old != active:
                saved, first, second = active, saved, first
            active = ""
        return (active, pending, saved, first, second)


def rows(mode, refusals=False):
    old = "" if mode == "fresh" else "o"
    defaults = [""] if mode in ("drop", "remove") else (["n", "o"] if old else ["n"])
    flags = (False, True)
    for new in defaults:
        for before, after, upgrade, exclude in product(
                flags if old else [False], flags if new else [False], flags, flags):
            for disk in dict.fromkeys(["", old, new, "x"]):
                if (not old and bool(disk) and not after) != refusals:
                    # A single unowned plain file aborts the whole batch.
                    continue
                # Each slot can match any previous value, be absent or
                # introduce a new value. This enumerates equality classes.
                for pending in dict.fromkeys(["", old, new, disk, "p"]):
                    for saved in dict.fromkeys(["", old, new, disk, pending, "v"]):
                        yield Row(mode, before, after, upgrade, exclude, old, new, disk, pending, saved)


def check(mode, base):
    cases = {f"etc/t{i}": case for i, case in enumerate(rows(mode))}
    tree = base / "root"
    tree.mkdir()

    def pkg(name, version, field=None):
        items = [("etc/", None)]
        metadata = ""
        if field:
            for path, row in cases.items():
                if value := getattr(row, field):
                    items.append((path, value))
                    if getattr(row, field + "_backup"):
                        metadata += f"backup = {path}\n"
        return archive(base / (name + version), items, name=name, version=version, extra=metadata)

    apply(tree, [pkg("one", "1-1", "old"), pkg("two", "1-1")])
    for path, row in cases.items():
        file = tree / path
        if row.disk:
            file.write_text(row.disk)
        else:
            file.unlink(missing_ok=True)
        if row.pending:
            file.with_suffix(".pacnew").write_text(row.pending)
        if row.saved:
            file.with_suffix(".pacsave").write_text(row.saved)
            file.with_suffix(".pacsave.1").write_text("w")
    remove = ()
    if mode in ("remove", "replace"):
        remove = ("one",)
        packages = [pkg("three", "2-1", "new")]
    elif mode in ("give", "receive"):
        packages = [pkg("one", "2-1"), pkg("two", "2-1", "new")]
        if mode == "receive":
            packages.reverse()
    else:
        packages = [pkg("three" if mode == "fresh" else "one", "2-1", "new")]
    apply(tree, packages, remove=remove,
          no_upgrade={k for k, row in cases.items() if row.upgrade},
          no_extract={k for k, row in cases.items() if row.exclude})
    actual = {p.name: p.read_text() for p in (tree / "etc").iterdir()}
    for path, row in cases.items():
        result = tuple(actual.pop(Path(path).name + suffix, "") for suffix in
                       ("", ".pacnew", ".pacsave", ".pacsave.1", ".pacsave.2"))
        if result != row.expected():
            raise AssertionError((mode, path, row, row.expected(), result))
    if actual:
        raise AssertionError(actual)
    print(mode, len(cases), flush=True)
    return len(cases)


if __name__ == "__main__":
    total = 0
    for scenario in ("fresh", "same", "give", "receive", "drop", "replace", "remove"):
        with TemporaryDirectory() as temp:
            total += check(scenario, Path(temp))
    assert total == 8076, total
    print(total, "rows")
