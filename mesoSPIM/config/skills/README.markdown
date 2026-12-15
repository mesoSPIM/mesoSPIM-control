# mesoSPIM skills

A **skill** is a short procedure, written in Markdown, that an agent follows when a request
calls for it: "make a 2 x 2 tiled acquisition", "centre the sample", "find focus". The agent
already knows every Remote Control call (its name, fields and limits); a skill says how *this
lab* combines them, with its own defaults, step sizes, thresholds and order of steps.

A skill gives the agent no new powers. Every step still goes through the same validated
Remote Control calls, Core's limits, the busy gate and Stop.

This is the `skills` folder next to the microscope config files, where the AI Assistant of
PR #122 ("Remote Control: everything the GUI does as calls, the acquisition manager, skills, and
a lean AI Assistant") looks for them. The skills use that PR's file format, so one file serves
both kinds of agent:

- **The built-in AI Assistant (PR #122):** at **Connect** it reads every `*.md` file here, lists
  what it loaded and says why a file was left out. Add a skill by adding a file, remove one by
  deleting it.
- **Claude Code or another agent over MCP** (Remote Control tab, `http://127.0.0.1:42100/mcp`):
  point the agent at the skill file, or tell it the skill's name and this folder.

This README is named `.markdown`, not `.md`, on purpose: the assistant's loader takes every `*.md`
file in the folder for a skill, and would report a README without a skill head as one it could
not load.

## Skills in this folder

| File | What it does |
|---|---|
| [tiled-acquisition.md](tiled-acquisition.md) | N x M tiles with 10 % XY overlap, as the Tiling Manager builds them |

## The format

One file per skill, `<name>.md`. A head between two `---` lines, then the steps:

- **name**: short, lower case, unique in the folder; what `load_skill` is called with.
- **description**: one line. Until the skill is loaded this is all the agent sees of it, so it
  decides when the skill is used. Say what the skill achieves, not how.
- **tools**: the Remote Control calls the steps use, comma-separated. The AI Assistant warns at
  Connect when one does not exist (after a rename, say).
- **The body**: when it applies, the steps in order with the call for each, what to check after
  a step, when it is done, and what to report.

The whole file must stay under **6,000 characters** (the PR #122 loader refuses longer ones),
and should stay under about half a page: a loaded skill is kept in the conversation and paid for
on every later request.

## Template

Copy this into `<name>.md` and replace every `<...>`:

```markdown
---
name: <short-lower-case-name>
description: <One line: what the skill achieves, in the words an operator would use.>
tools: <call_one>, <call_two>, <call_three>
---
When: <the requests this skill is for, worded as people say them, and what it implies by default
(e.g. "tiles" means 10 % overlap in X and Y)>.

<Any numbers or formulas the lab relies on: defaults, step sizes, thresholds, safe intensities.>

Steps:
1. <call> <with what>. <What to read from its answer.>
2. <call> <with what>. <What to check; what to do if the check fails.>
3. <...>
   Done when <a measurable condition>. Otherwise repeat steps <x> to <y>, at most <n> times.

<What the skill must not do unasked, e.g. "Do not start the run unless the operator asked.">

Report: <what the operator is told at the end: what was done, the values used, what remains>.
```

## Writing a good skill

- **Cover a short request with a long procedure.** "Tile the sample in 2 x 2" needs a skill;
  "set the laser to 561 nm" does not.
- **Do one job.** Two procedures make two skills.
- **Use the real call names and fields** (`build_tiling_list`, `check_motion_limits`,
  `centre_move_um`, `focus_measure`). The skill says how to combine them, not what they are.
- **Hold the lab's conventions and numbers**, the things an operator takes for granted but an
  agent cannot guess: "tiles overlap by 10 %", the camera's 90 deg turn against the stage, safe
  intensities, the order channels are acquired in.
- **Say when to stop**: a bound on the number of rounds, or a measurable condition.
- **Check before acting**: limits, disk space, the list read back, before anything moves or runs.
- **Say what to report**, so the operator sees what was done and with which values.
- **Write down what went wrong once.** A skill is the place for "on 2026-12-15 a 2 x 2 table
  spaced 4000 x 2300 um left gaps in X", turned into the rule that prevents it.

## Testing one

1. In demo mode first (`start_mesoSPIM-*DEMO*.bat` or a demo config), then on the microscope
   with an operator present.
2. Two or three requests that should use the skill, worded the way people talk ("tile it 2 by 2",
   "I need the whole brain in four fields"), and a similar one that should not ("move x by
   100 um" must not build a tiling list).
3. Read the result back (`get_acquisition_list`, `get_position`, ...) and compare it with what
   the GUI's own tool (here the Tiling Manager) makes from the same input.

PR #122 also has a benchmark for skills (`mesoSPIM/test/ai_assistant/evals/`, run with
`python -m mesoSPIM.test.ai_assistant.evals.run --cases mesoSPIM/test/ai_assistant/evals/cases_skills.json --skills mesoSPIM/config/skills`).
