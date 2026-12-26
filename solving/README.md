# rattle-pacman planner

Plan an Arch Linux sync transaction from decoded package records.
The planner checks the complete proposed state, including packages left in place.
It cannot install packages or fetch repository data. Claude and Codex wrote the port.

## Example

After [building](#install), run this from the checkout.

```python
from types import SimpleNamespace
from solving import solve

app = SimpleNamespace(name="app", version="1-1", fields={"DEPENDS": ["abi>=2"]})
lib = SimpleNamespace(name="lib", version="1-1", fields={"PROVIDES": ["abi=2"]})
plan = solve({"core": {"app": app, "lib": lib}}, {}, ["app"])
print([p.name for p in plan.install])
```

```text
['lib', 'app']
```

## Install

Use the [project instructions](../README.md) for the Rattle toolchain on x86-64 Linux.
The following commands build just the planner and run its Python tests.

```sh
bazel build //solving:planner
export RP_PLANNER="$PWD/bazel-bin/solving/planner"
python3 -B -m unittest -v solving.tests.test_plan
```

## Requests and results

Pass repositories in priority order and an installed package map keyed by name.
Use validated records from one consistent snapshot for the target architecture.
Use ASCII names and relation expressions. Keep the records unchanged until the plan
has been consumed. The returned objects refer to the original records.

- `solve(repos, installed, targets)` resolves names, bounds such as `tool>=2`,
  `repo/name`, groups and virtual names. A group selects all its members.
- `upgrade=True` also looks for upgrades and declared replacements.
  `needed=True` skips explicit targets already at an equal version.
  `ignore` and `ignore_groups` take lists of names or shell patterns.
  Commas separate patterns. Explicit requests override these holds.
- A concrete match takes precedence. Among virtual providers the planner prefers
  a package already installed, then repository order and name, as in unattended
  selection. Use `strict_providers=True` to refuse unresolved ties.
- `Plan.install` and `Plan.repositories` are parallel tuples in installation order.
  `Plan.remove` lists retired records in local name order, including the old copy
  on reinstall. `Plan.cycles` lists paths closed by dependency edges.
  `Plan.dependencies` lists incoming names outside the explicit target set.
  Use it for a fresh root. An upgrade needs the previous installation reasons.
- `Refusal` reports a failed condition. A transport or process failure raises
  `ValueError`. No partial plan is returned.
- `info(repos, targets)` selects exact names. `search(repos, terms)` requires
  each term to match as a literal substring of the package name or as a
  case-insensitive Python regular expression in a name, description, group
  or provided name. Matching uses ASCII rules. Standalone character classes
  such as `[[:digit:]]` work. Mixed classes and full POSIX syntax are outside
  this subset. Both functions return repository and package pairs.

## Guarantees

The total Rattle function [decide](verify/src/lib.rt) returns exactly the ordered
IDs, removals and explicit roots in the [specification](verify/specs/Lib.antt)
when all conditions below hold. It returns no decision exactly when a condition
fails. Supply a stable ID per catalogue record, the full installed state, the
ordered candidates, resolved explicit IDs and any required cycle witnesses.

- Explicit roots occur in the installation. Final names and final IDs are unique.
- Each mandatory dependency has a concrete or virtual provider in the result.
  A version bound requires a versioned offer.
- No record conflicts with a different record in that result.
- Each removal identifies one original package in database order. An incoming
  package has its name or declares a matching replacement for its name and version.
- For each incoming dependency a provider remains installed, occurs earlier,
  or has a checked path of incoming dependency edges back to the user.

The [graph rules](check/specs/Lib.antt) use the shared
[relation and version semantics](../reading/version/specs/Lib.antt).
The proofs include a required success for a requested leaf with arbitrary name
and version, a real cycle, and rejection of a fabricated cycle path.

The resolver must succeed from an empty state with a single valid repository,
distinct concrete names, available unversioned concrete dependencies, no
conflicts, provisions or holds, and any subset of names as targets. It must
install exactly the reachable names, including cycles. This is tested on all
4,096 three-name graphs and target subsets. Another 1,024 two-name cases check
retention, removals and refusals against an independent set calculation.

## Limits

Selection, mapping records to IDs, process I/O and the text of refusals are tested.
The checker proves properties of a supplied proposal. It does not prove that
every request with a solution finds one. A selected provider can block a plan
that another provider would allow. Request the desired provider explicitly.
The checker scans the complete set of offers for each dependency and conflict.
Optional dependencies, file conflicts, signatures and installation are outside
the decision. Use pacman for changes to a live system.

## Documentation

- [Reference comparison](tests/comparison.md) describes the offline pacman test.
- [Resolver](src/decision.rt) implements provider selection and cycle discovery.

## License

[MIT](../LICENSE)
