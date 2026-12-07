# Blind judging packet: Relate by Neo4j Hackathon

You are an independent judge for the Relate by Neo4j Hackathon (relate.devpost.com). You have about **20 minutes** for this entry. Judge only what a real judge would see: the public repository and its README, the Devpost text (`SUBMISSION.md`), the demo script (`docs/DEMO.md`, standing in for the video) and what you can run yourself. Do not read `SPEC.md`, the `eval/` internals or git history before scoring; they are build material, not submission material. Be adversarial: the goal is to find lost points before the real judges do.

## 1. Setup you are allowed to use
- macOS or Linux with network access for installation only.
- Follow the README **literally**, starting from a fresh clone in an empty directory. Do not fix anything you are not told to fix. Every manual workaround you need is a reproducibility finding.
- No API keys are expected. If anything asks for one, that is a finding.

## 2. What to do (in this order, with time stamps)
1. **(0–2 min)** Read the README top section only. Write down, in one sentence each: what it does, who it is for, and why it needs a graph.
2. **(2–8 min)** Install and run the 3-command quickstart. Record wall-clock time per step, exact output of step 2, and any error.
3. **(8–12 min)** Open `out/report.html` at desktop width and at about 390 px (browser dev tools). Note whether you understand the main finding within 5 seconds.
4. **(12–16 min)** Run at least two queries from "Explore the ledger with Relate" and the `suggest` command. Note whether the graph relationships are doing real work or are decoration.
5. **(16–18 min)** Read `SUBMISSION.md` and `docs/DEMO.md`. Check every number in them against what you ran or what the README says is verified.
6. **(18–20 min)** Optional: `./eval.sh` (prints `SCORE …` on the last line) and `uv run pytest -q tests`.

## 3. Official rubric (verbatim from relate.devpost.com)
| Criterion | Points | Official wording |
|---|---|---|
| Creativity | 10 | How fresh is the project idea or its use of Relate? Higher scores go to projects that present an original idea or an inventive way to use Relate. |
| Relate and connected context | 30 | How effectively does the project use Relate's graph relationships to support its main use case? This includes how easily judges can use the submission of instructions, running, and exploring with Relate working as described. |
| Functionality and completeness | 25 | How much of the project's core use case works? |
| Usefulness | 20 | How clearly does the project address a real problem for an intended user? Who benefits and the does the project clearly show this. |
| Documentation and reproducibility | 15 | How clearly does the README explain the project and how to try it? |

Official submission requirements to verify:
- a public GitHub repository tagged with the topic `relate`;
- setup instructions a judge can follow;
- a demo video of ≤ 2 minutes, or a working demo link;
- meaningful use of Relate with a persistent store (in-memory-only apps are penalised);
- disclosure of Relate capabilities, third-party tools and significant AI use;
- for any paid LLM feature: the provider/model and where the judge's key goes.

Context: the gallery has about 260 other entries. Many are graph "checkers" with receipts: compliance, agent memory, release gates. Score novelty relative to that.

## 4. Score sheet (fill in; justify every deduction with a concrete observation)

```
Entry: Mutagraph                Judge:                 Date:
Platform / OS:                  relate --version:      Fresh clone? Y/N

Creativity (10):                    __ / 10
  + what is new:
  - what felt derivative:

Relate & connected context (30):    __ / 30
  Graph relationships essential to the use case? (0-15)   __
  Install/run/explore with Relate worked as described? (0-15) __
  - manual fixes needed:
  - in-memory only anywhere? Y/N

Functionality & completeness (25):  __ / 25
  quickstart step 2 output:
  report.html renders correctly at 1440 / 390? Y/N / Y/N
  suggest ran? before→after numbers seen:
  - broken or missing features:

Usefulness (20):                    __ / 20
  intended user (in your words):
  would that user adopt it? what blocks them?

Documentation & reproducibility (15): __ / 15
  minutes from clone to first result:
  numbers in README/Devpost that you could NOT reproduce:

TOTAL                               __ / 100

Top 5 point-losses (most expensive first), each with: criterion, points at risk, evidence, smallest fix
1.
2.
3.
4.
5.

Compliance flags (any = potential disqualification): repo private / no `relate` topic / video > 2:00 /
needs undisclosed API key / no AI disclosure / pre-contest code
```

## 5. Calibration
- **90+:** a judge could adopt it next week. It works first try from the README, and the graph is what makes it possible.
- **75–89:** strong and working, with clear friction or one weak criterion.
- **60–74:** works, but the graph is incidental, the instructions need fixing, or the user is unclear.
- Do not reward length, polish or claims you did not verify. Do penalise numbers you could not reproduce.
