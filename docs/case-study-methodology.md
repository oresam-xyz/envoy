# Case Study: Building a Complex Autonomous Agent with AI Assistance

## How a Phased, Documentation-First Approach Made a 50+ Feature System Manageable

---

## Overview

This case study documents the methodology used to build a sophisticated job application
agent — a system that discovers listings, enriches data, scores opportunities, and
automates application submission across dozens of job boards and ATS platforms. The
system grew to encompass email monitoring, a Vue 3 dashboard, LLM-powered answer
generation, browser automation, and proactive outreach, all built iteratively over
several months with Claude as the primary implementation partner.

The goal here is not to describe what was built, but **how the process worked** —
what kept it coherent as it scaled, what prevented regressions, and what patterns
made AI-assisted development effective at this complexity level.

---

## The Core Problem: Complexity at Scale

Any moderately complex software project faces a coherence problem when built
incrementally: later decisions contradict earlier ones, technical debt accumulates
invisibly, and the AI assistant loses context between sessions. This problem is
sharper with AI-assisted development because:

- Each conversation starts from zero unless context is provided
- The assistant will confidently implement ahead of plan if not constrained
- Without a single source of truth, the same problem gets solved differently each session
- Implicit architectural decisions get re-litigated every time

The methodology described here is specifically designed to solve these problems.

---

## Pillar 1: The Phase Table as a Contract

The foundation of the entire approach is a single, visible phase table maintained in
`CLAUDE.md` (the project's AI instructions file). Every feature, however small, gets
a row with three fields: a phase identifier, a status (`Complete` / `Pending` /
`Removed`), and a priority.

This table serves three functions simultaneously:

**1. It is a constraint.** The instructions include: *"Never implement ahead of the
current phase without being explicitly asked."* The table makes "the current phase"
unambiguous. The AI cannot accidentally build Phase 7 features while fixing a
Phase 3 bug.

**2. It is a shared memory.** Because the table lives in `CLAUDE.md` — which is
loaded into every conversation — it replaces the need to re-explain project state.
The AI can always see what exists, what is pending, and what was deliberately removed.

**3. It is a change log.** When a feature is descoped, it is marked `Removed` rather
than deleted. When a priority shifts, the priority column is updated. The table's
history tells the story of decisions made.

The identifier scheme matters too. Features are numbered hierarchically (`2.3e`, `4a.1`,
`7f.4`) rather than sequentially. This means related features cluster together visually,
sub-features are immediately recognisable as children of their parent, and inserting a
new sub-feature never requires renumbering anything.

---

## Pillar 2: Design Notes as Durable Context

Every phase entry in the table has a corresponding design note in a `Key Design
Decisions` section. The rule is explicit: *"Every phase and subtask added to this
table must have a corresponding short design note... Notes must capture: what it does,
how it works, key dependencies, and any important caveats. This ensures context from
planning discussions is never lost."*

This is the most counterintuitive part of the methodology. Writing design notes feels
like overhead. In practice, it is the single highest-leverage activity in the entire
process.

**Why:** The planning conversation — where the approach is debated, alternatives are
rejected, and the final design is agreed — contains information that does not appear
in the code. The code tells you what was built. The design note tells you why that
specific approach was chosen over the alternatives that were considered and rejected.

Without design notes, the same ground gets re-covered in every implementation session.
The AI (and the developer) must re-derive the right approach from first principles each
time. With design notes, the first two minutes of a session are spent reading the note,
and implementation begins immediately.

Design notes also serve as regression protection. When a later feature touches the same
system, the note surfaces the constraints that must be preserved. For example, the note
for the email monitoring system includes explicit prompt injection defences — seven
mandatory constraints for every LLM call that processes email content. These constraints
were decided once, written down once, and applied correctly in every subsequent session
without re-discussion.

---

## Pillar 3: Architectural Invariants as Hard Rules

Some decisions are made once and must never be revisited without deliberate intent.
These are elevated from notes to explicit constraints in the instructions:

- Framework-agnostic: no Claude/MCP dependency in core infrastructure
- No paid APIs
- One adapter failing must never stop others
- Raw responses always preserved in the database
- The public interface of key modules must remain stable
- Stubs must be clearly marked with the phase they belong to

The key insight is that constraints need to be *stated as constraints*, not buried in
design notes. If the AI must infer a constraint from architectural context, it will
sometimes infer wrong. If the constraint is written as a rule, it is applied consistently.

The constraint against implementing ahead of the current phase is the most important
of these. It prevents a common failure mode: the AI builds a sophisticated, elegant
solution to a problem that does not need to be solved yet, which then needs to be
unpicked before the simpler intermediate solution can be implemented correctly.

---

## Pillar 4: The Adapter Pattern as an Extensibility Contract

The system integrates with dozens of external platforms — job boards, ATS systems,
enrichment providers, email providers. Rather than handling this diversity ad hoc,
the entire system is built around a consistent adapter pattern:

- Every integration is a subclass of a base class
- Adding a new integration never requires modifying the runner/orchestrator
- Registration is declarative (`@register` decorator or equivalent)
- The base class defines the contract; implementations are isolated

This pattern was decided at the start and never changed. Its value compounds over time:
by the time the fifteenth job board adapter was added, the pattern was completely routine.
The AI knew exactly what to build, where to put it, and how to wire it in — because
the pattern was the same as the previous fourteen.

The pattern also makes delegation safe. When asking the AI to build a new adapter,
the instructions provide a complete playbook: classify bot difficulty, research the
form fields, decide on httpx vs Playwright, implement in a specific six-step order,
wire into the orchestrator using a specific checklist. This playbook means the AI
produces consistent output regardless of how different the underlying platform is.

---

## Pillar 5: Checklists for Repeating Patterns

Several operations in the system require touching multiple files simultaneously.
Adding a new discovery source, for example, requires updating five files: the database
seeding function, the config loader, the API route, the TypeScript types, and the
frontend settings view. Missing any one of these causes a silent failure — the toggle
appears in the UI but has no effect at runtime.

Rather than relying on the AI to remember all five files, the instructions include an
explicit checklist: *"when adding a discovery adapter, five files must all be updated
together or the dashboard toggle will be silently ignored at runtime."* The checklist
names each file and the specific change required.

This approach generalises. Any time a pattern is identified where multiple files must
change atomically, a checklist is written. The checklist is not documentation for a
human reader — it is an active constraint that the AI applies during implementation.

---

## Pillar 6: A Layered Approach to Risk

Not every feature carries the same risk. The methodology handles this by treating
different categories of work differently:

**Reversible, local work** (editing a file, running tests) proceeds without
confirmation. The AI acts immediately.

**Integration work** (new adapters, new DB tables) follows the adapter playbook and
checklist discipline. The approach is standardised; the risk is implementation error,
not design error.

**Irreversible or shared-state work** (pushing to remote, sending emails, database
migrations) requires explicit user confirmation. The distinction is the blast radius:
a bad file edit is trivially undone; a sent email is not.

The bot difficulty classification system illustrates this layering applied to a
technical problem. Before writing a single line of code for a new job board, the
methodology demands classifying the board on a 1–4 difficulty scale based on what
happens when you hit it with a plain HTTP request. The classification determines the
entire implementation strategy — not just the code, but the test approach, the
session handling, and the error handling. Getting the classification wrong wastes
the entire implementation. Getting it right means the implementation is mostly
mechanical.

---

## Pillar 7: Memory Across Sessions

The phase table and design notes handle feature-level context. A separate memory
system (file-based, indexed in `MEMORY.md`) handles session-level context: user
preferences, feedback on AI behaviour, project decisions that don't fit neatly into
the architecture documentation.

Four memory types are maintained:
- **User** — who the developer is, what they know, how they prefer to work
- **Feedback** — corrections and confirmations that should persist across sessions
- **Project** — time-sensitive decisions and constraints (with absolute dates, never relative)
- **Reference** — pointers to external systems and where information lives

The critical design decision here is what *not* to store. Code patterns, file paths,
architectural decisions, and git history are all derivable from the current state of
the project — storing them in memory means maintaining a stale copy of something that
can be read fresh. Memory is reserved for things that genuinely cannot be derived:
preferences, past corrections, and time-sensitive context.

---

## Pillar 8: Measurement Before Optimisation

A recurring pattern in the methodology is: decide, measure, then refine. The LLM
infrastructure is a good example. Rather than speculating about whether a 7B model
would be sufficient, a formal context audit was conducted — 20 real job descriptions
measured against a real CV, percentiles computed, the result written into the design
notes. The conclusion (7B is more than sufficient; truncate at 10K tokens as a
safeguard) was based on data, not intuition, and has not needed to be revisited.

The same principle applies to the scoring system. Signal weights are configurable
and exposed in the dashboard, but defaults were chosen based on observable outcomes
rather than theoretical reasoning. The monitoring phases (7a–7f) exist specifically
to produce the data needed to calibrate the system empirically rather than by feel.

---

## What Made AI-Assisted Development Work at This Scale

Looking back across the full build, a few things stand out as decisive:

**The CLAUDE.md file is a first-class artifact.** It is treated with the same care
as the codebase — updated when decisions change, read at the start of every session,
and trusted as the single source of truth. When the CLAUDE.md is out of date, the
session goes wrong. When it is current, sessions are fast and accurate.

**Design precedes implementation.** The methodology resists the temptation to "just
start coding." Every new adapter begins with a research phase — browser DevTools open,
API endpoints tested, form fields documented — before a line of code is written. This
is especially important with AI assistance, where confident-sounding implementation
of a wrong design is easy to produce and hard to catch.

**Patterns are named and documented before they are reused.** The adapter pattern,
the answer resolution chain, the bot difficulty classification, the `+app{id}` alias
scheme — all of these were explicitly named and documented when they were first
established, so subsequent uses could reference them by name rather than re-deriving
them.

**Failure modes are documented.** The playbook sections include explicit tables of
common failure modes and their fixes. These were written from real failures encountered
during development. A failure that costs an hour to diagnose the first time costs
nothing to diagnose the second time if the fix is written down.

**The human stays in the loop on decisions, not implementations.** The AI handles
the mechanical work of implementing a decided design. The developer handles the
judgment calls: what to build, in what order, and when a design needs to change.
This division of labour scales well because the judgment calls are relatively few
and high-value, while the implementation work is high-volume and well-defined.

---

## Conclusion

The methodology described here is not specific to this project. It is a general
approach to building complex systems with AI assistance that keeps the AI constrained,
the developer informed, and the system coherent across many months of development.

The core insight is simple: **AI assistance compounds when context is preserved and
constraints are explicit.** The phase table, design notes, architectural invariants,
adapter playbooks, and checklists are all mechanisms for preserving context and making
constraints explicit. Together, they turn a potentially chaotic process into one that
is surprisingly manageable — even as the system grows to a scale that would be
daunting to navigate without them.
