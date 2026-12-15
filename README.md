# Parallel Agent Team

Give the team one goal and watch a Manager coordinate four specialists using the [OpenAI Agents SDK for Python](https://openai.github.io/openai-agents-python/). The Architect, Developer, Researcher, and Marketing specialist work concurrently. They can ask each other questions, check a decision with the Manager, and continue their own assignments.

**The Manager waits for four individual reports before writing the final recommendation.** Python enforces that rule in [`agent_team.py`](agent_team.py). The model decides what advice to request and what to recommend.

## What happens during a run

```mermaid
flowchart TD
    G[Your goal] --> M[Manager creates four assignments]
    M --> A[Architect]
    M --> D[Developer]
    M --> R[Researcher]
    M --> K[Marketing]
    A --> L[Shared discussion and working notes]
    D --> L
    R --> L
    K --> L
    L --> F[Four specialists write reports in parallel]
    F --> W[Wait for four nonempty reports]
    W --> S[Manager writes one summary]
```

| Role | Responsibility |
| --- | --- |
| Manager | Assign work, resolve scope questions, and reconcile the reports. |
| Architect | Choose a design and explain a trade-off. |
| Developer | Assess feasibility, outline build steps, and propose a test. |
| Researcher | Identify a user need, an assumption, and a way to test it. |
| Marketing | Define an audience, a launch message, and one metric. |

The default task is to plan a movie discovery site with 500 titles, monthly updates, and no accounts. The brief explicitly asks the team to choose between a JSON file and a database. Pass your own goal to change the discussion.

## Quick start

Use Python 3.11 or later for `asyncio.TaskGroup`. You need an OpenAI API account with billing enabled and access to the model in `MODEL`. The example was tested with Python 3.14.3, `openai-agents==0.27.0`, and `gpt-6-luna`.

### 1. Get the code

```bash
git clone https://github.com/ankurgautam87/parallel-agent-team.git
cd parallel-agent-team
```

### 2. Install the SDK

On macOS or Linux, run these commands from the repository directory.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install "openai-agents==0.27.0"
```

On Windows, use PowerShell.

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install "openai-agents==0.27.0"
```

The SDK installs Pydantic, which the Manager uses to produce a structured set of assignments.

### 3. Configure API access

Set `OPENAI_API_KEY` in the shell that will launch Python. Follow the [OpenAI quickstart](https://developers.openai.com/api/docs/quickstart) for your platform. If you already exported the variable, use that same terminal. Keep the key out of the source file and version control.

### 4. Run the example

Each run makes **billable OpenAI API calls**. Start with the built-in movie-site brief.

```bash
python agent_team.py
```

To replace the entire brief, pass a quoted goal.

```bash
python agent_team.py "Plan an offline reading list for commuters. Decide how readers can save articles, test demand, and measure repeat use."
```

The agents produce plans and recommendations. Their only custom tool is `ask`. They have no browser, code execution, or deployment tools. Treat proposed research and implementation steps as work still to be done.

## Read the terminal output

| Label | What to look for |
| --- | --- |
| `[Assignment]` | One task from the Manager for each specialist. |
| `[Working]` | Four workers start. Their questions and replies can arrive in any order. |
| `[Question]` and `[Advice]` | The sender and recipient show who asked and who replied. |
| `[Notes]` | One set of working notes per specialist. |
| `[Manager]` | The discussion has closed and all four specialists can prepare reports. |
| `[Final report]` | Each specialist submits an individual report to the Manager. |
| `[Summary]` | The Manager combines the four reports into one recommendation. |

A successful run has **four** `[Final report]` entries followed by **one** `[Summary]`. The order of the specialists can change. The number of consultations also varies.

## How the code works

### One plan, two points where everyone waits

1. **Plan.** The Manager returns an `Assignments` object with one required field per role. The program rejects blank assignments before starting work.
2. **Collaborate.** `in_parallel(collaborate)` creates one asyncio task per role. Each worker starts with the same goal and assignments. Once all four finish, the program takes a snapshot of the shared discussion, including late replies.
3. **Report.** `in_parallel(submit_report)` gives every specialist the same snapshot. A fast writer cannot influence a slower writer by finishing first.
4. **Consolidate.** The Manager receives the full log, including the four reports. A missing or empty report stops the run before this step.

The same helper runs both parallel phases.

```python
async def in_parallel(work):
    async with asyncio.TaskGroup() as group:
        tasks = {name: group.create_task(work(name), name=name) for name in ROLES}
    return {name: task.result() for name, task in tasks.items()}
```

Exiting the `TaskGroup` waits for every task. If one task raises an error, the group cancels unfinished siblings and propagates the failure. See [Python task groups](https://docs.python.org/3/library/asyncio-task.html#task-groups).

### How a question travels

Suppose the Architect wants to know whether one file can support the catalogue.

1. The Architect calls `ask` with `Developer` and a question.
2. The tool records the question and starts a short, separate run of the Developer role with the current shared log.
3. That run has no consultation tools. It can answer immediately even if the Developer's main task is waiting for advice from the Architect.
4. The tool logs the reply and returns it to the Architect. The Architect can ask the Manager for a decision and then finish the original assignment.

This is a consultation. The original specialist retains responsibility for the report. The answering role sees recorded messages and notes, with no access to another worker's unpublished work. The [SDK orchestration guide](https://developers.openai.com/api/docs/guides/agents/orchestration) explains when a transfer of responsibility is useful.

## Use the team from Python

```python
import asyncio
from agent_team import run_team

reports, summary = asyncio.run(run_team("Plan a shared reading list for a book club."))
print(reports["Architect"])
print(summary)
```

In a notebook with an active event loop, use `await run_team(goal)` directly. The function prints progress and returns a dictionary keyed by role plus the Manager's summary.

## Change the behavior

| Setting in `agent_team.py` | Effect |
| --- | --- |
| `GOAL` | Changes the built-in brief used when you omit the command-line argument. |
| `MODEL` | Selects the model for all five roles. Choose one that supports function calling and structured outputs. |
| `MAX_QUESTIONS` | Limits consultations per specialist, including questions to the Manager. The default is three. |
| `ROLES` | Changes the responsibilities of the specialists. If you rename a role, update `Assignments`, `Recipient`, and any role-specific prompts as well. |
| `collaborate()` | Contains the demonstration instruction asking the Architect to consult the Developer and then the Manager. Remove that instruction to let the Architect choose every consultation. |

## Cost, privacy, and troubleshooting

- **Cost.** With no consultations or retries, a successful run needs ten model calls. These cover one plan, four sets of notes, four reports, and one summary. A typical consultation adds a reply and a follow-up model turn. The question limit controls usage but does not set a spending cap.
- **Shared context.** The goal, assignments, questions, advice, and reports are sent to the model and printed in the terminal. The project log lives in memory for one run. SDK tracing is disabled. Avoid including secrets in a goal or sharing terminal output that contains confidential information.
- **Missing credentials or model access.** Confirm that the current shell exports `OPENAI_API_KEY` and that your API project can use the selected model.
- **Rate limits.** Four specialists can make requests at once. Check the project's request and token limits before retrying. Reducing `MAX_QUESTIONS` can reduce the total number of requests.
- **No summary.** Inspect the first underlying error in the traceback. A task failure can appear inside an `ExceptionGroup`. Earlier model calls may still incur charges.
