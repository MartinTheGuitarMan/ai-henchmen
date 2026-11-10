# Launcher smoke run (2026-11-10)
Purpose: prove the bench launcher machinery live (preflight, smoke test, probe, grade on the Mini's sandbox, DONE). Not a model evaluation: gemma3:4b via the Mini, 3 tasks.
PASS: exit 0, DONE marker, a .graded file with a result row per task, vm lease released and VM down afterwards.
FAIL: any non-zero exit, missing graded rows, or a VM left up or leased.

Result (2026-11-10): first attempt exit 2 (the launcher started the Air's VM instead of the Mini's: fixed, vm.sh now runs on the docker host over ssh). Second attempt: exit 0, DONE, 3 graded rows, lease released. FAIL on one point: the Mini's VM was left up, because the launcher never called `vm.sh down`. Fixed (unlease then down); the VM was stopped by hand. The machinery works live; the down fix is covered by a test, not re-run live.
