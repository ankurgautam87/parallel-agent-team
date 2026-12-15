"""Run a manager and four concurrent specialists using the OpenAI Agents SDK.

Use Python 3.11+ and openai-agents. Run 'python agent_team.py' for the movie-site
demo or pass a quoted project goal.
Each run makes billable API requests. All five roles share the printed project log.
"""

import asyncio
import sys
from typing import Literal

from agents import Agent, ModelSettings, RunConfig, Runner, function_tool
from pydantic import BaseModel

MODEL = "gpt-6-luna"
MAX_QUESTIONS = 3  # Per assignment, including questions to the Manager.
CONFIG = RunConfig(tracing_disabled=True)
GOAL = (
    "Plan a movie discovery site with 500 movies, monthly updates and no accounts. "
    "Choose JSON or a database, propose a build plan and a launch message."
)
ROLES = {
    "Architect": "Choose the design and explain one trade-off.",
    "Developer": "Check feasibility and propose build steps and a test.",
    "Researcher": "Identify a user need, an assumption and how to test it.",
    "Marketing": "Propose a target audience, launch message and one metric.",
}
Recipient = Literal["Manager", "Architect", "Developer", "Researcher", "Marketing"]


class Assignments(BaseModel):
    """The Manager supplies all four assignments in one model response."""

    Architect: str
    Developer: str
    Researcher: str
    Marketing: str


async def in_parallel(work):
    # Leaving the group waits for every role. A failure cancels unfinished work.
    async with asyncio.TaskGroup() as group:
        tasks = {name: group.create_task(work(name), name=name) for name in ROLES}
    return {name: task.result() for name, task in tasks.items()}


async def run_team(goal):
    # This project log is shared only within this run.
    log = []

    def record(sender, recipient, kind, text):
        line = f"[{kind}] {sender} → {recipient}: {text}"
        log.append(line)
        print(line, flush=True)

    def brief():
        return f"Goal: {goal}\nProject log:\n" + "\n".join(log)

    manager = Agent(
        name="Manager",
        model=MODEL,
        instructions="Coordinate the team. Resolve scope questions and flag assumptions.",
    )
    team = {"Manager": manager}
    for name, job in ROLES.items():
        team[name] = Agent(name=name, model=MODEL, instructions=job)

    # 1. Every specialist starts with the same goal and all four assignments.
    plan = await Runner.run(
        manager.clone(output_type=Assignments),
        f"Goal: {goal}\nGive each role a specific planning task they can start now.\n"
        + "\n".join(f"{role}: {job}" for role, job in ROLES.items()),
        run_config=CONFIG,
    )
    if not isinstance(plan.final_output, Assignments):
        raise RuntimeError("The Manager did not return a complete set of assignments.")
    assignments = plan.final_output.model_dump()
    for name in ROLES:
        if not assignments[name].strip():
            raise RuntimeError(f"Missing assignment for {name}.")
        record("Manager", name, "Assignment", assignments[name])
    kickoff = brief()

    # A specialist can ask any colleague, including the Manager, for advice.
    def consultation_tool(sender):
        count = 0

        @function_tool(failure_error_function=None)
        async def ask(recipient: Recipient, question: str) -> str:
            """Ask a colleague for advice or check a decision with the Manager."""
            nonlocal count
            if recipient == sender:
                return "Choose a different colleague."
            if count >= MAX_QUESTIONS:
                return "Consultation limit reached. Finish your report with open questions."
            count += 1
            record(sender, recipient, "Question", question)
            # Answer from the latest shared log, without waiting for the recipient's
            # main task. Even simultaneous A → B and B → A questions can complete.
            answer = await Runner.run(
                team[recipient],
                brief() + f"\nYou are {recipient}. Answer {sender} in at most two "
                f"sentences. The specific question is: {question}",
                run_config=CONFIG,
            )
            if not answer.final_output or not answer.final_output.strip():
                raise RuntimeError(f"{recipient} returned empty advice to {sender}.")
            record(recipient, sender, "Advice", answer.final_output)
            return answer.final_output  # The original specialist resumes here.

        return ask

    # 2. The four assignments overlap. Only the specialist asking a question
    # waits for its reply. Each role gets its own consultation budget.
    async def collaborate(name):
        specialist = team[name].clone(
            tools=[consultation_tool(name)],
            # This serializes questions within one role only.
            model_settings=ModelSettings(parallel_tool_calls=False),
        )
        prompt = (
            f"{kickoff}\nYou are {name}. Your task: {assignments[name]}\n"
            f"Use ask up to {MAX_QUESTIONS} times to consult any teammate or the Manager. "
            "Share working notes in at most 60 words. Flag assumptions. "
            "This is planning only. Do not claim completed research or implementation."
        )
        if name == "Architect":
            prompt += (
                " First ask the Developer about feasibility. Then ask the Manager "
                "to resolve a scope decision based on that advice."
            )
        print(f"[Working] {name}", flush=True)
        result = await Runner.run(
            specialist, prompt, max_turns=MAX_QUESTIONS + 2, run_config=CONFIG
        )
        if not result.final_output or not result.final_output.strip():
            raise RuntimeError(f"{name} returned empty working notes.")
        record(name, "Team", "Notes", result.final_output)

    await in_parallel(collaborate)

    # 3. Everyone sees the same completed discussion, including late replies.
    # Freeze it so the order reports arrive cannot influence the other reports.
    discussion = brief()
    print("[Manager] Waiting for all four individual reports.", flush=True)

    async def submit_report(name):
        result = await Runner.run(
            team[name],
            f"{discussion}\nYou are {name}. Your task: {assignments[name]}\n"
            "Use the discussion to write your individual final report to the Manager "
            "in at most 80 words. Include unresolved issues. This is a plan only.",
            run_config=CONFIG,
        )
        report = result.final_output
        if not report or not report.strip():
            raise RuntimeError(f"{name} returned an empty report.")
        record(name, "Manager", "Final report", report)
        return report

    # 4. Only a successful group of four reports can reach the Manager's summary.
    reports = await in_parallel(submit_report)
    summary = await Runner.run(
        manager,
        brief() + "\nSynthesize all four reports for the owner. Give a recommendation, "
        "a next step per role, and unresolved decisions. Keep it under 180 words.",
        run_config=CONFIG,
    )
    if not summary.final_output or not summary.final_output.strip():
        raise RuntimeError("The Manager returned an empty summary.")
    record("Manager", "You", "Summary", summary.final_output)
    return reports, summary.final_output


if __name__ == "__main__":
    asyncio.run(run_team(" ".join(sys.argv[1:]) or GOAL))
