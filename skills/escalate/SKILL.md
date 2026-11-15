---
name: escalate
description: How a Claude session applies an `escalate` result returned by an ai-henchmen minion tool (classify, extract, summarize, tag, translate, score) when the escalation ladder is on.
---

# Applying an `escalate` result

The minion server never calls a Claude model. When its local levels (minion, judge) fail the code checks twice each,
it returns, instead of an answer:

```json
{"escalate": "haiku", "reason": "MINION_NOT_IN_SOURCE x2",
 "attempts": [{"level": "minion", "error": "MINION_NOT_IN_SOURCE"}, {"level": "minion", "error": "MINION_NOT_IN_SOURCE"},
              {"level": "judge", "error": "MINION_NOT_IN_SOURCE"}, {"level": "judge", "error": "MINION_NOT_IN_SOURCE"}]}
```

`escalate` is one of `haiku`, `sonnet`, `top_model`. It is a proposal: you apply it. It carries no model text.

## What to do

1. **Check the step is not sensitive.** If the step touches private input (the call had `sensitive=true`, which is the
   default), the server will not return `escalate`; it raises the failure with `[ladder: privacy]`. Never send a
   sensitive step to a cloud model yourself either, and do not do it in this session: stop and tell the human, or
   retry the minion call locally (for example with a different hint or smaller input).
2. **Start a subagent one rung up**, with `model` set to the named level (`haiku`, `sonnet`, or the top model for
   `top_model`). Do not start higher than named.
3. **Give it the step and the error codes only.** The brief is the original task (the same instruction and the same
   public text you gave the minion) plus the list of failed attempts as codes, for example
   "a local minion failed twice with MINION_NOT_IN_SOURCE". Never paste a failed model output; there is none in the
   result and you should not fetch it.
4. **Say in one line that you escalated**, for example: `Escalated extract to Haiku after two MINION_NOT_IN_SOURCE failures.`
5. **If that rung also fails twice** (a check you can run in code fails, or the answer is empty), go one rung further
   up the same way: haiku, then sonnet, then top model. Two failures per rung, the same as the server. After the top
   model, stop and tell the human.
6. Do not change the caller's `sensitive` flag to get an `escalate`. `sensitive=false` is for public text only.

## What not to do

- Do not retry the same minion call in a loop; the server already counted the failures.
- Do not escalate on `MINION_DOWN`, `MINION_BACKEND_ERROR`, `MINION_LOAD_FAILED`, `MINION_RATE_LIMITED`,
  `MINION_BUSY`, `MINION_BAD_INPUT`, `MINION_BAD_CONFIG` or `MINION_PRIVACY`. Those are errors, not an `escalate` result: a dead backend is not a reason
  to ask a more expensive worker.
- A result with `[ladder: escalation_exhausted]` in the error means the ladder budget ran out. Report it; do not
  escalate on your own.

Turning the ladder on: set `MINION_ESCALATION` to a policy (inline JSON or a file path). See
`docs/escalation-criteria.md` and `minions/ladder.py`.
