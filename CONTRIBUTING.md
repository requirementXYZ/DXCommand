# Contributing

Thanks for looking. This is a hobby project for CW and FT8 DXers, and the
most valuable contribution is not code — it is **telling me what happens on a
real radio**, because the author is not licensed yet and can only test against
a simulator.

## The most useful things you can do

1. **Run it against your rig** and report what OmniRig does or doesn't do —
   the 10-step smoke test in the README walks through it.
2. **Try a real cluster / RBN feed** and say whether the mode classification
   and split parsing match what you'd expect.
3. **Tell me the workflow is wrong.** Judgement from someone who has sat on a
   real pileup beats any feature list, including "this is solved better by X".

Questions and "it works but…" belong in
[Discussions](https://github.com/requirementXYZ/DXCommand/discussions);
reproducible faults in [Issues](https://github.com/requirementXYZ/DXCommand/issues).
Security problems: see [SECURITY.md](SECURITY.md) — please don't file those publicly.

## Getting set up

```
git clone https://github.com/requirementXYZ/DXCommand.git
cd DXCommand
pip install -r requirements-dev.txt
run_demo.bat
```

Demo mode simulates the rig, the cluster and WSJT-X, so you can develop
everything except the COM and telnet edges with no hardware attached.

## Before opening a pull request

```
python -m pytest tests -q      # all green
python -m ruff check .         # clean
```

CI runs both on Windows for Python 3.11 and 3.13, audits dependencies, builds
the packaged exe and proves it actually starts. That last check exists because
a silent build failure once shipped a stale binary in three consecutive
releases — please don't remove it.

## House style

- **Simulator-first.** Every external dependency (rig, cluster, WSJT-X, solar,
  LoTW) has a simulator or an injectable fetcher behind the same interface. New
  integrations should follow suit so they stay testable without hardware.
- **Comments explain *why*.** The code says what it does; a comment earns its
  place by recording the reason, the constraint, or the bug it prevents.
- **Tests pin behaviour, not implementation** — and where a bug is fixed, add
  the test that would have caught it.
- **Treat external data as hostile.** Cluster comments, FT8 messages and solar
  figures all reach the DOM; escape them or build nodes with `textContent`.
- Runtime dependencies stay pinned in `requirements.txt`; tools live in
  `requirements-dev.txt`. The version lives only in `app/__init__.py`.

## Licence

Contributions are accepted under the [GPL-3.0](LICENSE) licence that covers the
project.
