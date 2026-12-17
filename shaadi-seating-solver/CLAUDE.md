@AGENTS.md

# Claude Code notes

- Start every ticket in **plan mode**: read the ticket in `docs/ROADMAP.md`, propose a plan, wait for approval, then implement.
- Read only the docs the ticket needs. `AGENTS.md` is already loaded.
- Work test-first for solver code: write the failing test, show it fail, implement, show it pass.
- Run `make check` before reporting a ticket complete and paste the tail of its output.
- For anything AWS (Amplify Gen 2, CDK, Step Functions), fetch the current docs first and cite the URL in your commit message.
- When you learn a gotcha, append it to the Gotchas section of `AGENTS.md`.
- Keep answers short: what changed, what is left, what you need from me.
- Prompt templates live in `docs/AGENT_PLAYBOOK.md`.
