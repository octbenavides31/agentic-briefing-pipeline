"""
The orchestrator.

Two layers, and the split is the main design decision in the whole repo.

Layer 1 is mechanical. It fetches, parses, and folds results into the store. It
is cheap, it is deterministic, and it always runs.

Layer 2 is the agent. It is expensive, it is the stage most likely to fail, and
it is optional. If it doesn't run, layer 1's output still ships.

Keeping them separate means a bad day for the model is a degraded briefing
rather than no briefing, and it means the expensive stage only ever sees the
items layer 1 has already established are new.

    python pipeline.py                  # one run against the bundled fixtures
    python pipeline.py --demo-state     # four runs, showing the state machine
    python pipeline.py --degraded       # same run with the agent stage failing
"""

import argparse
import json
from datetime import datetime, timedelta
from pathlib import Path

from agent import AgentStage, StubAgentRunner, SubprocessAgentRunner, describe_sandbox
from render import render
from sources import DeeplinkSource, default_sources, is_due
from state import ISO, ItemStore, iso

ROOT = Path(__file__).parent
FIXTURES = ROOT / "fixtures"
OUT = ROOT / "out"

# Fixed so two runs over unchanged fixtures produce identical output. In
# production this is datetime.now(); it is a parameter everywhere so the tests
# can control time instead of sleeping.
DEMO_START = datetime(2026, 3, 2, 7, 30, 0)


def collect(sources, store, schedule, now, force=False, log=print):
    """Layer 1. Returns per-source status. Never raises."""
    store.begin_run()
    status, counts = {}, {"new": 0, "updated": 0, "relisted": 0}

    for source in sources:
        if isinstance(source, DeeplinkSource):
            status[source.name] = "deeplink"
            continue
        if not is_due(source, now, schedule, force):
            status[source.name] = "skipped, not due"
            continue
        try:
            items = source.collect(now)
        except Exception as exc:  # noqa: BLE001 - one bad source is not a bad run
            status[source.name] = f"failed: {type(exc).__name__}"
            log(f"  FAIL {source.name}: {type(exc).__name__}")
            continue

        for item in items:
            result = store.upsert(item, now)
            if result:
                counts[result] += 1
        schedule[source.name] = iso(now)
        status[source.name] = f"ok, {len(items)}"
        log(f"  ok   {source.name}: {len(items)}")

    aged = store.age_out(now)
    if aged:
        log(f"  aged {len(aged)} items out of the active window")
    return status, counts, aged


def build(store, analysis, briefing, status, sources, now):
    OUT.mkdir(exist_ok=True)
    meta = {
        "generated": now.strftime("%Y-%m-%d %H:%M"),
        "sources_total": len(sources),
        "sources_ok": sum(1 for v in status.values() if v.startswith("ok")),
    }
    deeplinks = [(s.name, s.path) for s in sources if isinstance(s, DeeplinkSource)]
    html = render(store, analysis, briefing, meta, deeplinks)

    (OUT / "briefing.html").write_text(html, encoding="utf-8")
    (OUT / "state.json").write_text(json.dumps(store.to_dict(), indent=2), encoding="utf-8")
    return OUT / "briefing.html"


def run(now=DEMO_START, store=None, schedule=None, analyzed=None,
        runner=None, force=False, log=print):
    """One full pass. Returns everything a caller might want to assert on."""
    store = store if store is not None else ItemStore()
    schedule = schedule if schedule is not None else {}
    analyzed = analyzed if analyzed is not None else {}
    runner = runner or StubAgentRunner()
    sources = default_sources(FIXTURES)

    status, counts, aged = collect(sources, store, schedule, now, force, log)

    stage = AgentStage(runner, OUT / "work", max_items=50, log=lambda m: log(f"  {m}"))
    profile = json.loads((FIXTURES / "profile.json").read_text(encoding="utf-8"))
    prompt = (ROOT / "prompt.md").read_text(encoding="utf-8")
    analysis, briefing = stage.run(store, profile, analyzed, prompt)
    analyzed.update(analysis)

    path = build(store, analysis, briefing, status, sources, now)
    return {"status": status, "counts": counts, "aged": aged,
            "analysis": analysis, "briefing": briefing, "out": path}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo-state", action="store_true",
                        help="four runs across simulated days, showing the state machine")
    parser.add_argument("--degraded", action="store_true",
                        help="run with the agent stage failing, to show fail-soft")
    parser.add_argument("--show-command", action="store_true",
                        help="print the argv a real agent subprocess would get")
    args = parser.parse_args()

    if args.show_command:
        print("agent subprocess would run:")
        print(describe_sandbox(SubprocessAgentRunner()))
        print("\ncwd is the scratch working directory, not the repo.")
        print("the agent sees only the files this stage wrote there.")
        return

    if args.demo_state:
        demo_state()
        return

    runner = StubAgentRunner(fail=args.degraded)
    print("run 1")
    result = run(runner=runner)
    print(f"\n{len(result['analysis'])} items analyzed, "
          f"{result['counts']['new']} new")
    print(f"wrote {result['out'].relative_to(ROOT)}")
    if args.degraded:
        print("agent stage failed and the briefing shipped anyway. that is the design.")


def demo_state():
    """
    The incremental state machine, visible.

    Four runs, so the behaviors that only show up over time are observable in
    one command instead of requiring you to wait four weeks.
    """
    store, schedule, analyzed = ItemStore(active_days=21), {}, {}
    runner = StubAgentRunner()
    quiet = lambda msg: None

    def show(label, now, result):
        counts = result["counts"]
        print(f"{label:<34} {now:%Y-%m-%d %H:%M}  "
              f"new {counts['new']:>2}  updated {counts['updated']:>2}  "
              f"relisted {counts['relisted']:>2}  aged {len(result['aged']):>2}  "
              f"active {len(store.active):>2}  archive {len(store.archive):>2}")

    print(f"{'':<34} {'when':<18} what changed\n" + "-" * 118)

    t0 = DEMO_START
    show("1 first ever run", t0, run(t0, store, schedule, analyzed, runner, log=quiet))

    t1 = t0 + timedelta(hours=2)
    show("2 two hours later", t1, run(t1, store, schedule, analyzed, runner, log=quiet))
    print(f"{'':<34} tier 2 sources skipped by the cadence gate, nothing refetched")

    # A source going dark: only the forum still answers.
    t2 = t0 + timedelta(days=25)
    store.begin_run()
    counts = {"new": 0, "updated": 0, "relisted": 0}
    for source in default_sources(FIXTURES):
        if source.name != "Sample Forum":
            continue
        for item in source.collect(t2):
            result = store.upsert(item, t2)
            if result:
                counts[result] += 1
    show("3 lab feed dark for 25 days", t2,
         {"counts": counts, "aged": store.age_out(t2)})
    print(f"{'':<34} archived, not deleted")

    t3 = t2 + timedelta(days=1)
    result = run(t3, store, schedule, analyzed, runner, force=True, log=quiet)
    show("4 lab feed comes back", t3, result)

    relisted = [r for r in store.active.values() if r.get("relisted")]
    if relisted:
        sample = relisted[0]
        print(f"\nrelisted item kept its original first_seen: "
              f"{sample['first_seen'][:10]}, not {iso(t3)[:10]}")
        print("without that, a source hiccup would make month-old items look brand new.")


if __name__ == "__main__":
    main()
