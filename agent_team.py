"""A Manager and four concurrent workers with inboxes, bounded waits and arbitration.

Python 3.11+, openai-agents and an exported OPENAI_API_KEY. Runs are billable.
Run python agent_team.py --deadlock-demo to trigger a real circular wait.
"""

import argparse
import asyncio
import sys
from collections import Counter
from dataclasses import dataclass
from itertools import count
from typing import Literal

from agents import Agent, ModelSettings, RunConfig, Runner, function_tool
from pydantic import BaseModel

MODEL = "gpt-6-luna"
MAX_QUESTIONS = 3
REPLY_SECONDS = 60
MANAGER_SECONDS = 90
PROJECT_SECONDS = 300
CONFIG = RunConfig(tracing_disabled=True)

GOAL = (
    "Plan a movie discovery site with 500 movies, monthly updates and no accounts. "
    "Choose JSON or a database, propose a build plan and a launch message."
)
DEMO_GOAL = (
    "Plan a reading-list app for commuters with unreliable internet. A single developer "
    "has two weeks. Decide whether version one needs cross-device sync. "
    "Leave that decision open until the Architect and Developer raise their dependencies."
)
# Only the opening questions are scripted. Both use the normal request path.
DEMO_QUESTIONS = {
    "Architect": ("Developer", "I need your feasibility sign-off before I can choose "
                  "local storage or a sync backend. What can we ship in two weeks?"),
    "Developer": ("Architect", "I cannot sign off until you decide whether cross-device "
                  "sync is required. Which storage design should I implement?"),
}
ROLES = {
    "Architect": "Choose the design and explain one trade-off.",
    "Developer": "Check feasibility and propose build steps and a test.",
    "Researcher": "Identify a user need, an assumption and how to test it.",
    "Marketing": "Propose a target audience, launch message and one metric.",
}
Recipient = Literal["Manager", "Architect", "Developer", "Researcher", "Marketing"]


class Assignments(BaseModel):
    Architect: str
    Developer: str
    Researcher: str
    Marketing: str


class Advice(BaseModel):
    status: Literal["answer", "partial", "blocked"]
    text: str


class Decision(BaseModel):
    status: Literal["resolve", "needs_owner"]
    guidance: str


@dataclass
class Question:
    id: int
    sender: str
    recipient: str
    text: str
    result: asyncio.Future
    escalated: bool = False
    responder: asyncio.Task | None = None

    @property
    def waiting_for(self):
        return "Manager" if self.escalated else self.recipient


@dataclass
class Reply:
    id: int
    sender: str
    text: str


@dataclass
class Escalation:
    reason: str
    questions: list[Question]


@dataclass
class Report:
    sender: str
    text: str


class NeedsOwner(RuntimeError):
    """The Manager cannot safely settle an issue within the available time."""


class Team:
    def __init__(self, goal):
        self.goal = goal
        self.agents = {
            name: Agent(name=name, model=MODEL, instructions=job)
            for name, job in ROLES.items()
        }
        self.agents["Manager"] = Agent(
            name="Manager", model=MODEL,
            instructions="Coordinate the team. Resolve scope questions and flag assumptions.",
        )
        self.inboxes = {name: asyncio.Queue() for name in self.agents}
        self.state = {name: "IDLE" for name in self.agents}
        self.waiting: dict[str, Question] = {}
        self.ids = count(1)
        self.used = Counter()
        self.log = []
        self.reports = {}

    def record(self, kind, text):
        line = f"[{kind}] {text}"
        self.log.append(line)
        print(line, flush=True)

    def brief(self):
        return f"Goal: {self.goal}\nProject log:\n" + "\n".join(self.log)

    async def call(self, agent, prompt):
        result = await Runner.run(
            agent, prompt, max_turns=MAX_QUESTIONS + 2, run_config=CONFIG
        )
        output = result.final_output
        if output is None or (isinstance(output, str) and not output.strip()):
            raise RuntimeError(f"{agent.name} returned empty output.")
        return output

    def cycle_from(self, sender):
        # Each worker can wait for just one response at a time.
        path = []
        name = sender
        while name in self.waiting:
            path.append(self.waiting[name])
            name = path[-1].waiting_for
            if name == sender:
                return path
        return []

    def escalate(self, reason, questions):
        # Replace conflicting edges together. The Manager never waits on a worker
        # to arbitrate, even while its separate report collector is waiting.
        for q in questions:
            self.state[q.sender] = "BLOCKED"
            q.escalated = True
            if q.responder and q.responder is not asyncio.current_task():
                q.responder.cancel()
        ids = ", ".join(f"Q{q.id}" for q in questions)
        self.record("Escalation", f"{reason}. Manager will settle {ids}.")
        self.inboxes["Manager"].put_nowait(Escalation(reason, questions))

    async def ask(self, sender, recipient, question):
        if sender == recipient:
            return "Choose another role."
        if sender in self.waiting:
            raise RuntimeError(f"{sender} already has a pending question.")
        if self.used[sender] >= MAX_QUESTIONS:
            return "Question limit reached. Report any open issues."
        self.used[sender] += 1
        q = Question(next(self.ids), sender, recipient, question,
                     asyncio.get_running_loop().create_future())

        # Atomic on this event loop: no await between registration, cycle check
        # and routing. No lock is held while waiting for a model or a colleague.
        self.waiting[sender] = q
        self.state[sender] = "WAITING"
        self.record(f"Wait Q{q.id}", f"{sender} → {recipient}: {question}")
        cycle = self.cycle_from(sender)
        if cycle:
            path = " → ".join([item.sender for item in cycle] + [sender])
            self.record("Cycle", path)
            self.escalate("Circular wait", cycle)
        else:
            self.inboxes[recipient].put_nowait(q)

        try:
            reply = await q.result
            self.record(f"Resume Q{q.id}", f"{sender} received guidance from {reply.sender}.")
            return reply.text
        finally:
            self.waiting.pop(sender, None)
            self.state[sender] = "WORKING"

    async def answer(self, q):
        # The inbox handler has no ask tool. It can serve a request even while
        # its role's main assignment is waiting, or after its report was sent.
        try:
            async with asyncio.timeout(REPLY_SECONDS):
                advice = await self.call(
                    self.agents[q.recipient].clone(output_type=Advice),
                    self.brief() + f"\nAnswer Q{q.id} from {q.sender}: {q.text}\n"
                    "Use at most two sentences. Mark partial when provisional advice "
                    "is useful, or blocked when a decision is required to proceed.",
                )
        except TimeoutError:
            advice = Advice(status="blocked", text="Reply timed out")
        if q.escalated or self.waiting.get(q.sender) is not q:
            return
        if advice.status == "blocked" or not advice.text.strip():
            self.escalate(advice.text.strip() or "Empty advice", [q])
            return
        text = ("Provisional: " if advice.status == "partial" else "") + advice.text
        self.inboxes[q.sender].put_nowait(Reply(q.id, q.recipient, text))

    async def arbitrate(self, case):
        requests = "\n".join(
            f"Q{q.id} {q.sender} needs {q.recipient}: {q.text}" for q in case.questions
        )
        try:
            async with asyncio.timeout(MANAGER_SECONDS):
                decision = await self.call(
                    self.agents["Manager"].clone(output_type=Decision),
                    self.brief() + f"\nResolve this escalation: {case.reason}\n{requests}\n"
                    "Make one clear, reversible decision for the group. Give each "
                    "blocked role an immediate next action that requires no further "
                    "sign-off. Use at most 70 words. If only the owner can decide, "
                    "select needs_owner and state the question for the owner.",
                )
        except TimeoutError as exc:
            raise NeedsOwner(f"Manager timed out on {requests}") from exc
        if decision.status == "needs_owner" or not decision.guidance.strip():
            raise NeedsOwner(decision.guidance or requests)
        ids = ", ".join(f"Q{q.id}" for q in case.questions)
        self.record(f"Manager decision {ids}", decision.guidance)
        for q in case.questions:
            self.inboxes[q.sender].put_nowait(Reply(q.id, "Manager", decision.guidance))

    async def listen(self, name):
        # Dispatch model work separately so this inbox can always process replies.
        inbox = self.inboxes[name]
        async with asyncio.TaskGroup() as handlers:
            while True:
                message = await inbox.get()
                try:
                    if isinstance(message, Question):
                        if not message.escalated:
                            message.responder = handlers.create_task(self.answer(message))
                    elif isinstance(message, Reply):
                        q = self.waiting.get(name)
                        if q and q.id == message.id and q.waiting_for == message.sender:
                            # Retire the edge before waking the worker. Late replies
                            # can neither create false cycles nor overwrite a decision.
                            del self.waiting[name]
                            if not q.result.done():
                                if not q.escalated:
                                    self.record(f"Advice Q{q.id}", f"{message.sender} → {name}: {message.text}")
                                q.result.set_result(message)
                    elif isinstance(message, Escalation) and name == "Manager":
                        handlers.create_task(self.arbitrate(message))
                    elif isinstance(message, Report) and name == "Manager":
                        if message.sender in self.reports or not message.text.strip():
                            raise RuntimeError(f"Invalid report from {message.sender}")
                        self.reports[message.sender] = message.text
                        self.record("Final report", f"{message.sender} → Manager: {message.text}")
                    else:
                        raise RuntimeError(f"Unexpected message for {name}")
                finally:
                    inbox.task_done()

    def consultation_tool(self, sender):
        @function_tool(failure_error_function=None)
        async def ask(recipient: Recipient, question: str) -> str:
            """Consult a colleague or the Manager, then resume with their answer."""
            return await self.ask(sender, recipient, question)
        return ask

    async def wait_for_decisions(self, name):
        # A fast worker can finish its notes while the Manager is arbitrating
        # another pair's dispute. Keep serving the inbox, but don't draft a
        # report from a snapshot that already has a known decision pending.
        while pending := {
            q.result for q in self.waiting.values() if q.escalated and not q.result.done()
        }:
            self.state[name] = "WAITING"
            await asyncio.wait(pending)
        self.state[name] = "WORKING"

    async def work(self, name, assignment, rendezvous):
        self.state[name] = "WORKING"
        self.record("Working", name)
        if rendezvous and name in DEMO_QUESTIONS:
            # Both tasks reach this point before either sends its first question.
            await rendezvous.wait()
            await self.ask(name, *DEMO_QUESTIONS[name])

        worker = self.agents[name].clone(
            tools=[self.consultation_tool(name)],
            model_settings=ModelSettings(parallel_tool_calls=False),
        )
        prompt = (
            f"{self.brief()}\nYou are {name}. Your assignment: {assignment}\n"
            f"You have {MAX_QUESTIONS - self.used[name]} questions remaining. Use ask "
            "when needed. Follow any Manager decision already recorded. "
            "Share working notes in at most 50 words. This is planning only."
        )
        if name == "Architect" and not rendezvous:
            prompt += " Consult the Developer on feasibility and the Manager on scope."
        notes = await self.call(worker, prompt)
        self.record("Notes", f"{name} → Team: {notes}")

        await self.wait_for_decisions(name)
        report = await self.call(
            self.agents[name],
            f"{self.brief()}\nYou are {name}. Your assignment: {assignment}\n"
            "Send your individual final report to the Manager in at most 70 words. "
            "Apply any recorded Manager decision. Flag uncertainties. Do not claim "
            "that proposed work has been performed.",
        )
        self.inboxes["Manager"].put_nowait(Report(name, report))
        self.state[name] = "COMPLETED"

    async def run(self, deadlock_demo=False):
        manager = self.agents["Manager"]
        self.record("Goal", self.goal)
        plan = await self.call(
            manager.clone(output_type=Assignments),
            self.brief() + "\nAssign one short planning task per role. Leave decisions "
            "to the team.\n" + "\n".join(f"{n}: {job}" for n, job in ROLES.items()),
        )
        assignments = plan.model_dump()
        for name in ROLES:
            if not assignments[name].strip():
                raise RuntimeError(f"Missing assignment for {name}.")
            self.record("Assignment", f"Manager → {name}: {assignments[name]}")

        rendezvous = asyncio.Barrier(2) if deadlock_demo else None
        self.state["Manager"] = "WORKING"
        async with asyncio.TaskGroup() as group:
            listeners = [group.create_task(self.listen(n)) for n in self.inboxes]
            await self.run_workers(assignments, rendezvous)
            await self.inboxes["Manager"].join()
            for listener in listeners:
                listener.cancel()

        if self.waiting or self.reports.keys() != ROLES.keys():
            raise RuntimeError("Unresolved questions or missing reports. No summary.")
        self.record("Manager", "4/4 reports received. No unresolved waits. Consolidating.")
        summary = await self.call(
            manager, self.brief() + "\nCombine the four reports in at most 150 words. "
            "Use the Manager's decisions to reconcile any earlier conflicting advice. "
            "Explain the decision that resolved any circular wait and how each "
            "affected role can proceed. Flag any remaining trade-offs.",
        )
        self.record("Summary", f"Manager → You: {summary}")
        self.state["Manager"] = "COMPLETED"
        return self.reports, summary

    async def run_workers(self, assignments, rendezvous):
        async with asyncio.TaskGroup() as group:
            for name in ROLES:
                group.create_task(self.work(name, assignments[name], rendezvous), name=name)


async def run_team(goal, *, deadlock_demo=False):
    async with asyncio.timeout(PROJECT_SECONDS):
        return await Team(goal).run(deadlock_demo)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run a four-specialist planning team.")
    parser.add_argument("--deadlock-demo", action="store_true",
                        help="Start with conflicting Architect and Developer requests.")
    parser.add_argument("goal", nargs="*", help="Optional goal for a normal run")
    args = parser.parse_args()
    if args.deadlock_demo and args.goal:
        parser.error("--deadlock-demo uses its own reading-list scenario")
    try:
        asyncio.run(run_team(DEMO_GOAL if args.deadlock_demo else " ".join(args.goal) or GOAL,
                             deadlock_demo=args.deadlock_demo))
    except* NeedsOwner as errors:
        def explain(group):
            for exc in group.exceptions:
                if isinstance(exc, BaseExceptionGroup):
                    explain(exc)
                else:
                    print(f"[Owner needed] {exc}", file=sys.stderr)
        explain(errors)
        raise SystemExit(1) from None
    except* TimeoutError:
        sys.exit("Project deadline reached. Review open questions before retrying.")
