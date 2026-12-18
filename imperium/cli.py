"""Play Imperium in a terminal.

    python -m imperium.cli                          # mock backend
    python -m imperium.cli --script playthrough.txt # scripted run
    python -m imperium.cli --backend databricks --bindings bindings/my_workspace.yaml
"""
from __future__ import annotations

import argparse
import shlex
import sys
from pathlib import Path

from .game import Game, GameOver
from .world import build_mock, load_config

HELP = """
Commands
  status                              your rank, favour, wealth and groups
  missions                            open missions
  sql <statement>                     run SQL as yourself (or just type SELECT/GRANT/SHOW ...)
  ask <space> <question>              ask a Genie space (sibylla, annona)
  view <dashboard>                    view a published dashboard
  publish <dashboard> embed|viewer    publish with embedded or viewer credentials
  share <genie|dashboard|job> <id> <principal> <CAN_VIEW|CAN_RUN|CAN_EDIT|CAN_MANAGE|none>
  run <job>                           run a job
  runas <job> <principal>             change who a job runs as
  petition <PRIVILEGE> on <TYPE> <name>   ask Augustus for a grant
  join <group>                        ask Augustus to enrol you in a group
  answer <mission> <value>            report a mission's answer
  letter                              (in exile) write home
  end                                 end the year
  goto <year>                         end years until <year> (e.g. 18BC, AD9, -18, 9)
  quit
"""

SQL_HEADS = {"SELECT", "WITH", "GRANT", "REVOKE", "ALTER", "SHOW", "DESCRIBE", "DROP", "UNDROP", "INSERT"}


def parse_year(text: str) -> int:
    t = text.strip().upper().replace(" ", "")
    if t.endswith("BC"):
        return -int(t[:-2])
    if t.startswith("AD"):
        return int(t[2:])
    return int(t)


def handle(game: Game, line: str) -> bool:
    line = line.strip()
    if not line or line.startswith("#"):
        return True
    head, _, rest = line.partition(" ")
    cmd = head.lower()
    try:
        if head.upper() in SQL_HEADS:
            cmd, rest = "sql", line
        if cmd in ("quit", "exit"):
            return False
        if cmd == "help":
            print(HELP)
        elif cmd == "status":
            print(game.status())
        elif cmd == "missions":
            for m in game.missions():
                print(f"  [{m['id']}] {m['title']}: {m['prompt'].strip()}\n     hint: {m.get('hint', '')}")
        elif cmd == "sql":
            r = game.sql(rest)
            if r is not None and r.columns:
                print(r.pretty())
            elif r is not None:
                print("  OK")
        elif cmd == "ask":
            space, _, q = rest.partition(" ")
            out = game.ask(space, q)
            if out:
                print(f"  Genie: {out[0]}")
                if out[1] is not None:
                    print(out[1].pretty())
        elif cmd == "view":
            out = game.view(rest.strip())
            for name, r in (out or {}).items():
                print(f"  -- {name}\n{r.pretty()}")
        elif cmd == "publish":
            dash, mode = rest.split()
            game.publish(dash, mode.lower().startswith("embed"))
            print("  Published.")
        elif cmd == "share":
            kind, oid, who, level = rest.split()
            game.share(kind, oid, who, level)
            print("  Done.")
        elif cmd == "run":
            r = game.run(rest.strip())
            if r is not None:
                print("  Job ran.")
        elif cmd == "runas":
            job, who = rest.split()
            game.runas(job, who)
        elif cmd == "petition":
            parts = shlex.split(rest)
            on = [p.lower() for p in parts].index("on")
            game.petition(" ".join(parts[:on]), parts[on + 1], parts[on + 2])
        elif cmd == "join":
            game.join(rest.strip())
        elif cmd == "answer":
            mid, _, value = rest.partition(" ")
            game.answer(mid, value)
        elif cmd == "letter":
            game.letter()
        elif cmd == "end":
            game.end_year()
        elif cmd == "goto":
            target = parse_year(rest)
            while not game.over and game.year < target:
                game.end_year()
        else:
            print("  Unknown command. Type help.")
    except GameOver as e:
        print(f"  {e}")
    except (ValueError, IndexError) as e:
        print(f"  Could not parse that: {e}")
    return not game.over or cmd in ("status", "help")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Imperium: Unity Catalog in Augustan Rome")
    ap.add_argument("--world", default=str(Path(__file__).parent.parent / "worlds" / "rome_27bc.yaml"))
    ap.add_argument("--backend", choices=["mock", "databricks"], default="mock")
    ap.add_argument("--bindings", help="bindings YAML for the databricks backend")
    ap.add_argument("--script", help="file of commands to run")
    ap.add_argument("--choices", default="ask", choices=["ask", "yes", "no"],
                    help="how to answer event choices")
    args = ap.parse_args(argv)

    cfg = load_config(args.world)
    if args.backend == "mock":
        backend = build_mock(cfg)
    else:
        from .backends.databricks import DatabricksBackend
        backend = DatabricksBackend.from_files(cfg, args.bindings)

    def chooser(prompt: str) -> bool:
        if args.choices != "ask":
            ans = args.choices == "yes"
            print(f"  ? {prompt} -> {'yes' if ans else 'no'}")
            return ans
        return input(f"  ? {prompt} [y/N] ").strip().lower().startswith("y")

    print("IMPERIUM. Your favour with Augustus is your access. Type help.")
    game = Game(cfg, backend, chooser=chooser)
    if args.script:
        for line in Path(args.script).read_text().splitlines():
            if line.strip() and not line.startswith("#"):
                print(f"\n> {line}")
            if not handle(game, line):
                break
        return 0
    while True:
        try:
            line = input("\n> ")
        except EOFError:
            break
        if not handle(game, line):
            break
    return 0


if __name__ == "__main__":
    sys.exit(main())
