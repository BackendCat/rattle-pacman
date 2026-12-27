"""Run against an actual planner, including the process boundary."""
from itertools import product
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import patch

from solving import Refusal, _batch, solve, info, search


def pkg(name, version="1-1", **fields):
    return SimpleNamespace(name=name, version=version,
                           fields={key.upper(): value.split() for key, value in fields.items()})


def db(*packages):
    return {p.name: p for p in packages}


def run(*packages, targets=("a",), installed=(), **options):
    return solve({"core": db(*packages)}, db(*installed), targets, **options)


def names(packages):
    return [p.name for p in packages]


class Solver(TestCase):
    def test_order_and_reinstall(self):
        a, b, c = pkg("a", depends="b c"), pkg("b", depends="c"), pkg("c")
        plan = run(a, b, c, installed=[a])
        self.assertEqual(plan.install, (c, b, a))
        self.assertEqual(plan.remove, (a,))
        self.assertEqual(plan.dependencies, ("c", "b"))
        self.assertFalse(run(a, b, c, installed=[a, b, c], needed=True).install)
        self.assertEqual(run(a, b, c, installed=[c]).install, (b, a))

    def test_needed_preserves_explicit_targets(self):
        old, new = pkg("tool"), pkg("tool", "2-1")
        repos = {"fast": db(new, pkg("app", depends="tool>=2")), "stable": db(old)}
        targets = ["stable/tool=1-1"]
        plan = solve(repos, db(old), targets, upgrade=True, needed=True)
        self.assertEqual((plan.install, plan.remove), ((), ()))
        with self.assertRaisesRegex(Refusal, "missing dependency tool>=2"):
            solve(repos, db(old), targets + ["app"], needed=True)
        plan = run(old, pkg("other", replaces="tool"), installed=[old],
                   targets=["tool"], upgrade=True, needed=True)
        self.assertEqual((plan.install, plan.remove), ((), ()))

    def test_needed_checks_every_requested_provision(self):
        new, old = pkg("b", provides="abi=2"), pkg("b")
        for targets in (["abi>=2"], ["b", "abi>=2"], ["abi>=2", "b"]):
            plan = run(new, installed=[old], targets=targets, needed=True)
            self.assertEqual((plan.install, plan.remove, plan.dependencies), ((new,), (old,), ()))
        self.assertFalse(run(new, installed=[new], targets=["abi>=2"], needed=True).install)

    def test_needed_can_use_the_requested_build_for_a_dependency(self):
        app = pkg("app", depends="abi>=2")
        old, new = pkg("b"), pkg("b", provides="abi=2")
        plan = run(app, new, installed=[old], targets=["b", "app"], needed=True)
        self.assertEqual((plan.install, plan.remove, plan.dependencies), ((new, app), (old,), ()))

    def test_needed_keeps_provider_priority_and_strict_ties(self):
        app, abi = pkg("app", depends="abi"), pkg("abi")
        b, c = pkg("b", provides="abi"), pkg("c", provides="abi")
        options = dict(installed=[pkg("b"), pkg("c")], targets=["b", "c", "app"],
                       needed=True, strict_providers=True)
        with self.assertRaisesRegex(Refusal, "ambiguous provider for abi: b, c"):
            run(b, c, app, **options)
        self.assertEqual(run(b, c, app, abi, **options).install, (abi, app))

    def test_needed_allows_the_requested_build_to_replace_another_name(self):
        app = pkg("app", depends="abi")
        a, old = pkg("a"), pkg("b")
        new = pkg("b", provides="abi", replaces="a", conflicts="a")
        plan = run(app, new, installed=[a, old], targets=["b", "app"], needed=True, upgrade=True)
        self.assertEqual((plan.install, plan.remove, plan.dependencies), ((new, app), (a, old), ()))

    def test_providers(self):
        a = pkg("a", depends="abi>=2")
        b, c = pkg("b", provides="abi=3"), pkg("c", provides="abi=2")
        self.assertEqual(run(a, c, b).install, (b, a))
        with self.assertRaisesRegex(Refusal, "ambiguous provider for abi: b, c"):
            run(a, b, c, strict_providers=True)
        self.assertEqual(run(a, b, c, targets=["a", "c"], strict_providers=True).install, (c, a))
        self.assertEqual(run(a, b, c, ignore=["b"]).install, (c, a))
        self.assertEqual(run(b, c, targets=["abi"], installed=[c], strict_providers=True).install, (c,))
        with self.assertRaisesRegex(Refusal, "ambiguous provider"):
            run(b, c, targets=["abi"], installed=[b, c], strict_providers=True)
        with self.assertRaisesRegex(Refusal, "missing dependency abi"):
            run(a, b, ignore=["b"])
        for provision in ("abi", "abi=1"):
            with self.assertRaisesRegex(Refusal, "missing dependency abi>=2 required by a"):
                run(a, pkg("b", "9-1", provides=provision))

    def test_alternative_versions(self):
        old = pkg("old", "2-1")
        a = pkg("a", replaces="old<2", conflicts="old<2")
        self.assertFalse(run(a, targets=[], upgrade=True, installed=[old]).remove)
        self.assertEqual(run(a, installed=[old]).install, (a,))
        newer = pkg("old", "2-2")
        with self.assertRaisesRegex(Refusal, "missing dependency old=2-1 required by kept"):
            run(newer, targets=[], upgrade=True, installed=[old, pkg("kept", depends="old=2-1")])
        with self.assertRaisesRegex(Refusal, "conflict between a and b"):
            run(pkg("a", conflicts="abi>=2"), pkg("b", provides="abi=2"), targets=["a","b"])

    def test_repo_group_and_versions(self):
        a = pkg("a", "2-1", groups="tools")
        b = pkg("b", groups="tools")
        other = pkg("a", "3-2", groups="tools")
        repos = {"core": db(a), "extra": db(b, other)}
        self.assertEqual(solve(repos, {}, ["tools"]).install, (a, b))
        self.assertEqual(solve(repos, {}, ["extra/a"]).install, (other,))
        self.assertEqual(solve(repos, {}, ["a>2"]).install, (other,))
        self.assertEqual(solve(repos, {}, ["a=2", "a"]).install, (a,))
        self.assertEqual(solve(repos, {}, ["a"], ignore=["a"]).install, (a,))
        with self.assertRaisesRegex(Refusal, "target not found"):
            solve(repos, {}, ["a>3"])

    def test_upgrade(self):
        old = pkg("a", "1-1")
        a = pkg("a", "1:1-1", groups="hold")
        b = pkg("b")
        plan = run(a, b, targets=[], upgrade=True, installed=[old, b])
        self.assertEqual(plan.install, (a,))
        self.assertEqual(plan.remove, (old,))
        self.assertFalse(run(a, installed=[old], targets=[], ignore_groups=["hold"], upgrade=True).install)
        self.assertFalse(run(old, installed=[a], targets=[], upgrade=True).install)

    def test_ignore_patterns(self):
        a, b, c = pkg("a", "2"), pkg("b", "2", groups="hold"), pkg("c", "2")
        old = [pkg("a", groups="legacy"), pkg("b"), pkg("c")]
        for kwargs in (dict(ignore=["a,b"]), dict(ignore=["[ab]*"]),
                       dict(ignore_groups=["leg?cy,h*"])):
            plan = run(a, b, c, installed=old, targets=[], upgrade=True, **kwargs)
            self.assertEqual(plan.install, (c,))
            self.assertEqual(plan.remove, (old[2],))
        self.assertEqual(run(a, b, c, targets=["hold"], ignore=["*"]).install, (b,))

    def test_installed_group_hold_applies_to_indirect_choices(self):
        old = pkg("b", groups="hold")
        new = pkg("b", "2-1", replaces="a")
        user = pkg("user", depends="b>=2")
        options = dict(installed=[old], ignore_groups=["hold"])
        with self.assertRaisesRegex(Refusal, "missing dependency b>=2"):
            run(user, new, targets=["user"], **options)
        plan = run(new, installed=[pkg("a"), old], ignore_groups=["hold"], targets=[], upgrade=True)
        self.assertEqual((plan.install, plan.remove), ((), ()))
        plan = run(user, new, targets=["user", "b"], **options)
        self.assertEqual((plan.install, plan.remove), ((new, user), (old,)))

    def test_explicit_replacement_overrides_its_own_hold(self):
        a, old = pkg("a"), pkg("b", groups="hold")
        new = pkg("b", "2-1", replaces="a", conflicts="a")
        plan = run(new, installed=[a, old], targets=["b"], ignore_groups=["hold"], upgrade=True)
        self.assertEqual((plan.install, plan.remove), ((new,), (a, old)))
        with self.assertRaisesRegex(Refusal, "conflict"):
            run(new, installed=[a, old], targets=["b"], ignore=["a"], upgrade=True)

    def test_replacement(self):
        old = pkg("old")
        a = pkg("a", replaces="old<=1", provides="old", conflicts="old")
        user = pkg("u", depends="old")
        plan = run(a, installed=[old, user], targets=[], upgrade=True)
        self.assertEqual(plan.install, (a,))
        self.assertEqual(plan.remove, (old,))
        with self.assertRaisesRegex(Refusal, "conflict"):
            run(a, installed=[old])
        with self.assertRaisesRegex(Refusal, "missing dependency old required by u"):
            run(pkg("a", replaces="old"), installed=[old, user], targets=[], upgrade=True)
        self.assertFalse(run(a, installed=[old], targets=[], upgrade=True, ignore=["old"]).remove)

    def test_check_untouched_records_and_self(self):
        with self.assertRaisesRegex(Refusal, "conflict"):
            run(pkg("a", provides="abi=3"), installed=[pkg("b", conflicts="abi>=2")])
        with self.assertRaisesRegex(Refusal, "missing dependency b required by c"):
            run(pkg("a"), installed=[pkg("c", depends="b")])
        with self.assertRaisesRegex(Refusal, "conflict"):
            run(pkg("a"), installed=[pkg("b", conflicts="c"), pkg("c")])
        self.assertEqual(names(run(pkg("a", provides="alias", conflicts="alias")).install), ["a"])

    def test_cycle(self):
        a, b = pkg("a", depends="b"), pkg("b", depends="a c")
        c = pkg("c")
        plan = run(a, b, c)
        self.assertEqual(plan.install, (c, b, a))
        self.assertEqual(plan.cycles, (("a", "b"),))
        self.assertEqual(run(pkg("a", depends="a")).cycles, (("a",),))

    def test_hostile_and_partial(self):
        for target in ["a b", "a\nQ", "a\0", "a\t", "a=>2", ""]:
            with self.assertRaises(Refusal):
                run(pkg("a"), targets=[target])
        with self.assertRaises(Refusal):
            run(pkg("a", provides="bad<2"))
        for status, data in [(0, b"OK\t0\t\t\t0"), (0, b"OK\t0\t\t\t0\nNO\tbad\n"),
                             (1, b"OK\t0\t\t\t0\n"), (0, b""), (0, b"OK\t1\t\t\t\n"),
                             (0, b"OK\t0 0\t\t\t\n"), (0, b"OK\t0\t0\t\t\n")]:
            with patch("solving.subprocess.run", return_value=SimpleNamespace(
                    stdout=data, returncode=status)), self.assertRaises(ValueError):
                run(pkg("a"))

    def test_queries(self):
        a, b = pkg("a", provides="abi=3", groups="apps"), pkg("b", desc="useful")
        repos = {"core": db(a, b)}
        self.assertEqual(info(repos, ["core/b"]), [("core", b)])
        self.assertEqual(search(repos, ["^ABI$", "apps"]), [("core", a)])
        self.assertEqual(search(repos, ["use"]), [("core", b)])
        with self.assertRaises(Refusal):
            search(repos, ["["])

    def test_retained_and_refused(self):
        # Two names, every dependency graph and cross-conflict, every
        # installed and requested subset. Reinstalling a root retires it.
        labels = "ab"
        subsets = [set(name for name, yes in zip(labels, mask) if yes)
                   for mask in product([False, True], repeat=2)]
        for da, db_, forbid in product(subsets, repeat=3):
            needs = {"a": da, "b": db_}
            packages = {n: pkg(n, depends=" ".join(sorted(needs[n])),
                               conflicts=labels[1-i] if n in forbid else "")
                        for i, n in enumerate(labels)}
            requests = [({n: packages[n] for n in old}, dict(targets=sorted(roots)))
                        for old, roots in product(subsets, repeat=2)]
            for (old, request), plan in zip(requests, _batch({"r": packages}, requests), strict=True):
                roots = set(request["targets"])
                # With only two names, any path to a different name has
                # length one after cycles have been removed.
                final = set(old) | roots | set().union(*(needs[n] for n in roots))
                missing = any(needs[n] - final for n in final)
                conflict = len(final) == 2 and bool(forbid)
                if missing or conflict:
                    self.assertIsInstance(plan, Refusal)
                    self.assertIn("missing dependency" if missing else "conflict", str(plan))
                else:
                    self.assertNotIsInstance(plan, Refusal)
                    self.assertEqual(set(names(plan.install)), roots | (final - set(old)))
                    self.assertEqual(set(names(plan.remove)), roots & set(old))

    def test_complete_small_graphs(self):
        # Every directed graph on three names, including self arcs. All
        # target subsets must succeed and install exactly the reachable set.
        labels = "abc"
        for bits in range(512):
            edges = {a: {b for j, b in enumerate(labels) if bits & (1 << (3*i+j))}
                     for i, a in enumerate(labels)}
            packages = [pkg(a, depends=" ".join(sorted(edges[a]))) for a in labels]
            requests = [({}, dict(targets=[n for n, take in zip(labels, mask) if take]))
                        for mask in product([False, True], repeat=3)]
            answers = _batch({"core": db(*packages)}, requests)
            for (_, request), plan in zip(requests, answers, strict=True):
                self.assertNotIsInstance(plan, Refusal)
                order = names(plan.install)
                reach = {n: set(edges[n]) for n in labels}
                for pivot in labels:
                    for n in labels:
                        if pivot in reach[n]:
                            reach[n].update(reach[pivot])
                want = set(request["targets"])
                for root in request["targets"]:
                    want.update(reach[root])
                self.assertEqual(set(order), want)
                for user in order:
                    for dep in edges[user]:
                        if user not in reach[dep]:
                            self.assertLess(order.index(dep), order.index(user))


if __name__ == "__main__":
    main()
