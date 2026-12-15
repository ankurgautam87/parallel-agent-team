# Parallel Agent Team

Give a Manager one goal. Four specialists work concurrently, exchange questions through individual inboxes, and report back independently. The Manager writes a summary after all four reports arrive.

This single-file Python example uses the [OpenAI Agents SDK](https://openai.github.io/openai-agents-python/). Its focus is a common coordination problem. **What happens when the Architect needs the Developer's answer and the Developer is waiting on the Architect?** Python detects the circular wait, the Manager makes a decision, and both workers resume their original tasks.

## Try the deadlock demo

Use Python 3.11 or newer, an OpenAI API project with billing enabled, and access to the model configured in [`agent_team.py`](agent_team.py). The project uses `gpt-6-luna` by default. The SDK installs Pydantic as a dependency.

```bash
git clone https://github.com/ankurgautam87/parallel-agent-team.git
cd parallel-agent-team
```

### macOS or Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install "openai-agents==0.27.0"
```

### Windows PowerShell

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install "openai-agents==0.27.0"
```

### Start the team

Export `OPENAI_API_KEY` in the same shell where you run Python. The [OpenAI quickstart](https://developers.openai.com/api/docs/quickstart) covers API access. Keep credentials out of prompts and source control.

Each run makes **billable model requests**. To see the available options without making a request, use `python agent_team.py --help`.

```bash
python agent_team.py --deadlock-demo
```

The team is planning a reading-list app for commuters. One developer has two weeks. The team needs to settle whether version one requires cross-device synchronization.

| Role | What the specialist needs |
| --- | --- |
| Architect | A feasibility assessment before choosing local storage or a sync backend |
| Developer | A storage decision before signing off on feasibility |
| Researcher | A user need and a way to test it |
| Marketing | An audience, a launch message, and a way to measure interest |

The two opening questions are fixed in `DEMO_QUESTIONS`. A two-party `asyncio.Barrier` starts those requests together so the example is repeatable. They use the same inboxes, wait graph and reply handling as ordinary questions. The Manager's decision, specialist reports and summary come from live model calls. The exact wording, question IDs and completion order can vary.

```mermaid
sequenceDiagram
    participant A as Architect
    participant D as Developer
    participant B as Wait graph
    participant M as Manager
    A->>B: Need a feasibility assessment from Developer
    D->>B: Need a storage decision from Architect
    B->>B: Detect a cycle and redirect both waits
    B->>M: Send one case with both questions
    M-->>A: Decision for the Architect's request ID
    M-->>D: Same decision for the Developer's request ID
    A->>M: Individual report
    D->>M: Individual report
    Note over M: Wait for Researcher and Marketing reports too
    M->>M: Consolidate all four reports
```

### What to look for in the terminal

| Event | Meaning |
| --- | --- |
| `[Wait Q…]` | A worker registers a question and waits for its own reply. |
| `[Cycle]` | Following the dependencies leads back to the starting role. Either role can appear first. |
| `[Escalation]` | The Manager receives one case containing the affected request IDs. |
| `[Manager decision …]` | The Manager chooses a way forward and gives each blocked worker a next step. |
| `[Resume Q…]` | A reply has matched the waiting worker's request and expected sender. |
| `[Final report]` | One worker submits its own report. The inbox stays available for questions. |
| `[Manager] 4/4` | All four distinct reports arrived and there are no outstanding waits. |
| `[Summary]` | The Manager combines the reports and explains any decisions. |

To verify the demo, match the two question IDs on the decision to the two resume events. Then look for one final report per specialist before the summary. Other work can appear between those events.

## Run a normal project

```bash
python agent_team.py
```

The default brief asks for a movie discovery site with 500 titles, monthly updates and no accounts. It explicitly requests a choice between a JSON file and a database. To replace the brief, pass your own goal.

```bash
python agent_team.py "Plan an offline reading list for students. Decide how to save articles and test demand."
```

A normal run has no forced circular wait. The Architect is prompted to consult the Developer and Manager. All specialists can decide what other advice they need. The team produces plans. It has no browsing, code execution or deployment tools.

## How the inboxes work

- **One queue per role.** Each specialist and the Manager has an `asyncio.Queue`. The Manager starts the four main assignments together using an `asyncio.TaskGroup`.
- **Two responsibilities per specialist.** `work()` handles the assignment. `listen()` processes incoming questions and replies independently. An inbox dispatches a short, tool-free model call to answer a question from the shared log. It can keep receiving messages while that call runs.
- **One outstanding request per worker.** `ask()` creates a numbered question and a future. The worker waits on the future without polling. The listener accepts a reply only when both the ID and expected sender match.
- **Independent completion.** Once a worker finishes its notes, it waits for any arbitration already in progress before drafting its report. Its inbox stays responsive. A new issue can still arise later, so the Manager uses the full discussion to reconcile reports.
- **One final check.** The Manager's inbox collects the reports. A duplicate, blank or missing report prevents a consolidated summary.

The log is shared within one process and one run. A reply uses the recipient's role and recorded project history. Unpublished intermediate work is unavailable to other model calls.

## How deadlocks are prevented

The `waiting` dictionary maps each waiting specialist to one question. A dependency from A to B means A cannot continue its assignment until B replies.

1. `ask()` registers the wait and `cycle_from()` traverses the outstanding dependencies. Both operations happen without an `await`, so another task on this event loop cannot interleave a registration with the check.
2. If the chain returns to its starting point, `escalate()` redirects every edge in the cycle to the Manager. It cancels obsolete response work and sends a single case to the Manager's inbox. The same check covers cycles of three or four specialists.
3. `arbitrate()` runs independently of report collection. The Manager cannot call other workers while resolving the case. It can decide immediately or ask for owner intervention.
4. When a decision arrives, each listener removes the matching dependency before waking its worker. A delayed reply from the original recipient cannot replace the Manager's decision.

This approach relies on one event loop and one outstanding request per specialist. Multiple processes would need coordinated storage and atomic updates across processes.

## Limits and failure handling

| Setting | Default | Behavior |
| --- | --- | --- |
| `MAX_QUESTIONS` | 3 per specialist | Includes the two demo participants' respective opening requests. |
| `REPLY_SECONDS` | 60 seconds | A slow response is escalated to the Manager. |
| `MANAGER_SECONDS` | 90 seconds | An arbitration timeout requires an owner decision. |
| `PROJECT_SECONDS` | 300 seconds | Cancels the run if the overall deadline expires. |

A partial answer is marked provisional. A blocked answer goes to the Manager. If a decision needs the owner, the run stops and prints the issue. Supply the missing constraint in a new normal run. There is no automatic resume after the process exits.

SDK tracing is disabled. Prompts and project messages are sent to OpenAI and printed in the terminal. Keep sensitive project information out of shared logs. More consultations increase model usage. Time and question limits do not impose a monetary spending cap.

## Call from Python

```python
import asyncio
from agent_team import run_team

reports, summary = asyncio.run(run_team("Plan a reading list for a book club."))
print(reports["Architect"])
print(summary)
```

In a notebook with a running event loop, use `await run_team(goal)` directly. To reproduce the coordinated conflict programmatically, import `DEMO_GOAL` and call `await run_team(DEMO_GOAL, deadlock_demo=True)`.

## Troubleshooting

- **Missing credentials or model access.** Check that the current shell has the API key configured and that your project can use `MODEL`. Any replacement must support tool calls and structured outputs.
- **Rate limits.** Several model requests can be active at once. Check the project's request and token limits. Reducing the question budget can reduce total usage.
- **No summary.** Check for an owner escalation, timeout or failed task. Python can wrap concurrent failures in an `ExceptionGroup`. Previously completed requests may still incur charges.
