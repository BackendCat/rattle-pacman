# Offline comparison with pacman

Run on a disposable x86-64 builder as the unprivileged tester account.
Use an unpacked public Arch image at `$ARCH` and a private absolute directory
`$DB` containing `sync/core.db` and `sync/extra.db`. The results files must be new.
Set `RP_PLANNER` to the absolute path of the built planner.

```sh
J="$PWD/solving/tests/judge.py"
python3 -I "$J" "$DB" "$DB/plain.jsonl" --arch "$ARCH"
python3 -I "$J" "$DB" "$DB/plain.jsonl"
python3 -I "$J" "$DB" "$DB/linked.jsonl" --linked --seed 2613 --count 256 --arch "$ARCH"
python3 -I "$J" "$DB" "$DB/linked.jsonl" --linked --seed 2613 --count 256
```

Each reference call uses a new private root and a synthetic local database.
The reference runs in print mode with no downloads. Its temporary configuration
disables signatures for the test databases only. Never use it for installation.
The generator samples one to five names per repository. Local packages use
old, current or newer versions, with some current provisions. The second
sample adds one retained consumer with a plain or exact dependency.
Requests mix names, pairs, groups, virtual names, version bounds, holds
and system upgrades. The replay checks the database hashes, all local fields,
request, refusal class or the entire ordered repository/name/version list.
The comparison exits unsuccessfully on an unexplained difference.

## Reference run

Pacman 7.1.0 with libalpm 16.0.1, C locale, x86-64.
The 300 core and 15,361 extra records came from these SHA-256 snapshots.

```text
core   0afbb43cfc04b4d676e626015756d2f7af6dc87c418e4f00c5d622859e9396c2
extra  4aed213cfbd31c2eb27d94eb5708a1c2fab2b31faaa3d61b19daa67804f06beb
```

| Seed | Operation | Exact plans | Missing target | Dependency refusal | Extra conflict refusal |
| --- | --- | ---: | ---: | ---: | ---: |
| 2612 | -S | 1455 | 79 | 0 | 2 |
| 2612 | -Su | 506 | 0 | 5 | 1 |
| 2613 | -S | 183 | 7 | 2 | 0 |
| 2613 | -Su | 49 | 0 | 15 | 0 |

In zero-based cases 31 (mate) and 1137 (budgie), pacman printed
dbus-broker-units. Both synthetic states contained dbus-daemon-units
without provisions. The incoming record declares a conflict with that name.
In case 1768, upgrades of LibreOffice language packs pulled both
libreoffice-fresh and libreoffice-still into the printed list. Each
declares a conflict with the other. The planner refused all three.
The comparison checks these declarations against the records. Print mode
does not show retirements or predict the outcome of an actual installation.
The separate solver tests check the removal list.
