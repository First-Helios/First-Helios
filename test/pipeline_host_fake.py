"""A stand-in for ``docker``, ``curl`` and ``sleep`` under the pipeline-host scripts (review R1-R3).

Never connects to Docker, PostgreSQL or the network. :func:`install` writes shims into a ``bin``
directory that run this file; the scripts under test find them first on ``PATH``. The simulated
host lives in one JSON state file and every invocation is appended to a JSON-lines log, so a test
can assert both what the script *asked for* and what the host *ended up as*.

The PostgreSQL cluster is a dict of databases. A database is ``{"rev", "tag", "rows",
"fence_stale"}``: ``rev`` is its ``alembic_version`` (``None``: never migrated), ``tag`` a
sentinel naming the data it holds (``None`` with ``rev`` ``None``: initdb's empty database).
A dump is a JSON file ``{"fake_dump": 1, "rev", "tag", "rows"}``; ``"truncated": true`` lists but
fails mid-restore, leaving a partial database, as a real truncated custom-format dump does.

Only the SQL the scripts send is understood; anything else fails loudly, so a script change that
the fake doesn't model shows up as a test failure instead of a silent pass. Faults
(``state["faults"]``) make the n-th (``nth`` 0: every) invocation whose command line contains
``match`` fail with ``exit``, or SIGKILL the calling script (``"kill_parent": true``) to model an
interrupted run.
"""

from __future__ import annotations

import copy
import json
import os
import re
import signal
import sys
from pathlib import Path
from typing import Any, NoReturn

DUMP_MARK = "fake_dump"
USER_RELATIONS = 7  # what the relation-count probe reports for a database holding data


class SqlError(Exception):
    """A statement PostgreSQL would refuse."""


def install(bin_dir: Path, state: Path, log: Path) -> None:
    """Write ``docker``, ``curl`` and ``sleep`` shims into ``bin_dir``."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    for tool in ("docker", "curl", "sleep"):
        shim = bin_dir / tool
        shim.write_text(
            "#!/bin/sh\n"
            f'FAKE_HOST_STATE="{state}" FAKE_HOST_LOG="{log}" '
            f'exec "{sys.executable}" "{Path(__file__).resolve()}" {tool} "$@"\n',
            encoding="utf-8",
        )
        shim.chmod(0o755)


def database(rev: str | None = None, tag: str | None = None, rows: int = 0) -> dict[str, Any]:
    """A database entry; no arguments: initdb's empty one."""
    return {"rev": rev, "tag": tag, "rows": rows, "fence_stale": False}


def dump_bytes(rev: str, tag: str, rows: int, *, truncated: bool = False) -> bytes:
    """A fake custom-format dump of a database at ``rev`` holding ``tag``."""
    body: dict[str, Any] = {DUMP_MARK: 1, "rev": rev, "tag": tag, "rows": rows}
    if truncated:
        body["truncated"] = True
    return json.dumps(body).encode()


def read_log(log: Path) -> list[list[str]]:
    """Every invocation, in order, as its argv (tool first)."""
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def sql_log(log: Path) -> list[str]:
    """Every SQL statement sent through psql, in order, whitespace-normalized."""
    out = []
    for argv in read_log(log):
        if "psql" in argv:
            out.extend(_statements(" ".join(_sql_args(argv[argv.index("psql") + 1 :]))))
    return out


# --- the simulator ---------------------------------------------------------------------------


def _fail(message: str, code: int = 1) -> NoReturn:
    sys.stderr.write(f"{message}\n")
    raise SystemExit(code)


def _faults(state: dict[str, Any], argv: list[str]) -> None:
    line = " ".join(argv)
    for fault in state.get("faults", []):
        if fault["match"] not in line:
            continue
        fault["seen"] = fault.get("seen", 0) + 1
        if fault.get("nth", 1) not in {0, fault["seen"]}:  # nth 0: every time
            continue
        _save(state)
        if fault.get("kill_parent"):
            os.kill(os.getppid(), signal.SIGKILL)
        sys.stdout.write(fault.get("stdout", ""))
        _fail(f"fake fault: {fault['match']}", fault.get("exit", 1))


def _sql_args(args: list[str]) -> list[str]:
    statements = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in {"-v", "-U", "-d"}:
            i += 2
            continue
        if arg == "-c" or (re.fullmatch(r"-[A-Za-z]*c", arg) is not None):
            statements.append(args[i + 1])
            i += 2
            continue
        i += 1
    return statements


def _statements(command: str) -> list[str]:
    return [" ".join(s.split()) for s in command.split(";") if s.strip()]


def _query(dbs: dict[str, Any], db: str, statement: str) -> str | None:  # noqa: C901, PLR0911, PLR0912 - one branch per statement the scripts send
    low = statement.lower()
    if low in {"begin", "rollback", "commit"}:
        return None
    if m := re.fullmatch(r"drop database (if exists )?(\w+) with \(force\)", low):
        if m[2] not in dbs and not m[1]:
            raise SqlError(f'database "{m[2]}" does not exist')
        dbs.pop(m[2], None)
        return None
    if m := re.fullmatch(r"create database (\w+) owner helios", low):
        if m[1] in dbs:
            raise SqlError(f'database "{m[1]}" already exists')
        dbs[m[1]] = database()
        return None
    if m := re.fullmatch(r"alter database (\w+) rename to (\w+)", low):
        if m[1] not in dbs:
            raise SqlError(f'database "{m[1]}" does not exist')
        if m[2] in dbs:
            raise SqlError(f'database "{m[2]}" already exists')
        if m[1] == db:
            raise SqlError("current database cannot be renamed")
        dbs[m[2]] = dbs.pop(m[1])
        return None
    if m := re.fullmatch(r"select count\(\*\) from pg_database where datname = '(\w+)'", low):
        return "1" if m[1] in dbs else "0"
    if "pg_terminate_backend" in low:
        return "0"
    here = dbs[db]
    if "pg_depend" in low:  # lib.sh's user-relation count
        return "0" if here["rev"] is None and here["tag"] is None else str(USER_RELATIONS)
    if low == "select version_num from alembic_version":
        if here["rev"] is None:
            raise SqlError('relation "alembic_version" does not exist')
        return str(here["rev"])
    if low == "select count(*) from gold.current_menu":
        if here["rev"] is None:
            raise SqlError('relation "gold.current_menu" does not exist')
        return str(here["rows"])
    if low.startswith("select setval('menu.admission_fence'"):
        here["fence_stale"] = False
        return None
    if low == "select menu.lock_admission()":
        if here["fence_stale"]:
            raise SqlError("Menu admission snapshot is stale; retry the whole transaction")
        return ""
    raise SqlError(f"fake: unsupported SQL: {statement}")


def _psql(state: dict[str, Any], db: str, args: list[str]) -> None:
    out = []
    for command in _sql_args(args):
        statements = _statements(command)
        dbs = copy.deepcopy(state["dbs"])  # one -c string is one transaction
        if len(statements) > 1 and any(
            re.match(r"(create|drop) database", s.lower()) for s in statements
        ):
            _fail("ERROR:  DROP/CREATE DATABASE cannot run inside a transaction block")
        try:
            for statement in statements:
                answer = _query(dbs, db, statement)
                if answer is not None:
                    out.append(answer)
        except SqlError as error:
            _save(state)
            sys.stdout.write("".join(f"{line}\n" for line in out))
            _fail(f"ERROR:  {error}")
        state["dbs"] = dbs
    _save(state)
    sys.stdout.write("".join(f"{line}\n" for line in out))


def _read_dump() -> dict[str, Any] | None:
    raw = sys.stdin.buffer.read()
    try:
        body = json.loads(raw)
    except ValueError:
        return None
    return body if isinstance(body, dict) and body.get(DUMP_MARK) == 1 else None


def _pg_restore(state: dict[str, Any], db: str, args: list[str]) -> None:
    body = _read_dump()
    if "-l" in args or "--list" in args:
        if body is None:
            _fail("pg_restore: error: could not read from input file: end of file")
        sys.stdout.write("; fake table of contents\n")
        return
    here = state["dbs"][db]
    if body is None:
        _fail("pg_restore: error: input file does not appear to be a valid archive")
    if body.get("truncated"):
        here.update(rev=None, tag="partial", rows=0)
        _save(state)
        _fail("pg_restore: error: could not read from input file: end of file")
    here.update(rev=body["rev"], tag=body["tag"], rows=body["rows"], fence_stale=True)
    _save(state)


def _postgres(state: dict[str, Any], tool: str, args: list[str]) -> None:
    if tool == "df":
        sys.stdout.write(
            "Filesystem 1024-blocks Used Available Capacity Mounted on\n"
            f"/dev/fake 999999999 1 {state.get('df_avail_kb', 10**9)} 1% {args[-1]}\n"
        )
        return
    db = args[args.index("-d") + 1]
    listing = tool == "pg_restore" and bool({"-l", "--list"} & set(args))
    if not listing and db not in state["dbs"]:
        _fail(f'FATAL:  database "{db}" does not exist', 2)
    if tool == "psql":
        _psql(state, db, args)
    elif tool == "pg_restore":
        _pg_restore(state, db, args)
    elif tool == "pg_dump":
        here = state["dbs"][db]
        sys.stdout.write(json.dumps({DUMP_MARK: 1, **{k: here[k] for k in ("rev", "tag", "rows")}}))
    else:
        _fail(f"fake: unsupported postgres tool {tool}", 3)


def _compose(state: dict[str, Any], args: list[str]) -> None:
    i = 0
    while args[i] in {"-f", "--env-file", "--profile"}:
        i += 2
    command, rest = args[i], args[i + 1 :]
    if command == "exec":
        rest = [a for a in rest if a != "-T"]
        if rest[0] != "postgres":
            _fail(f"fake: exec into {rest[0]}", 3)
        _postgres(state, rest[1], rest[2:])
    elif command == "stop" and rest == ["api"]:
        state["api"] = "down"
        _save(state)
    elif command == "up" and rest == ["-d", "api"]:
        state["api"] = "up"
        _save(state)
    elif command == "ps":
        sys.stdout.write("fake-migrate-id\n")
    elif command == "run" and "alembic" in rest:
        return
    elif command == "run" and "apps.menu_pipeline.swap_gate" in rest:
        sys.stdin.read()
        gate = state.get("gate", {})
        sys.stdout.write(gate.get("stdout", ""))
        sys.stderr.write(gate.get("stderr", ""))
        raise SystemExit(gate.get("exit", 0))
    else:
        _fail(f"fake: unsupported compose command {args}", 3)


def _docker(state: dict[str, Any], args: list[str]) -> None:
    if args[0] == "compose":
        _compose(state, args[1:])
    elif args[0] == "inspect":
        sys.stdout.write(f"{state.get('migrate_exit', 0)}\n")
    else:
        _fail(f"fake: unsupported docker command {args}", 3)


def _curl(state: dict[str, Any], args: list[str]) -> None:
    url = next(a for a in args if a.startswith("http"))
    code = 0 if state.get("api") != "up" and "127.0.0.1" in url else 200
    for part, override in state.get("http", {}).items():
        if part in url and code:
            code = override
    if "-w" in args:
        sys.stdout.write(f"{code:03d}")
    if not code:
        raise SystemExit(7)  # connection refused
    fail_on_http_error = any(
        a.startswith("-") and not a.startswith("--") and "f" in a for a in args
    )
    if fail_on_http_error and code >= 400:  # noqa: PLR2004 - curl -f's threshold
        raise SystemExit(22)


def _save(state: dict[str, Any]) -> None:
    Path(os.environ["FAKE_HOST_STATE"]).write_text(json.dumps(state, indent=1), encoding="utf-8")


def main() -> None:
    tool, args = sys.argv[1], sys.argv[2:]
    with Path(os.environ["FAKE_HOST_LOG"]).open("a", encoding="utf-8") as log:
        log.write(json.dumps([tool, *args]) + "\n")
    if tool == "sleep":
        return
    state = json.loads(Path(os.environ["FAKE_HOST_STATE"]).read_text(encoding="utf-8"))
    _faults(state, [tool, *args])
    if tool == "docker":
        _docker(state, args)
    else:
        _curl(state, args)


if __name__ == "__main__":
    main()
