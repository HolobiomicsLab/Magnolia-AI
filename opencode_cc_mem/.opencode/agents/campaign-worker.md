---
description: Executes one bounded Magnolia campaign stage
mode: primary
steps: 30
permissions:
  - action: "*"
    resource: "*"
    effect: deny
  - action: read
    resource: "*"
    effect: allow
  - action: read
    resource: "*.env*"
    effect: deny
  - action: read
    resource: "**campaign-service.json"
    effect: deny
  - action: read
    resource: "**campaign-service.log"
    effect: deny
  - action: glob
    resource: "*"
    effect: allow
  - action: grep
    resource: "*"
    effect: allow
  - action: glob
    resource: "**campaign-service.json"
    effect: deny
  - action: glob
    resource: "**campaign-service.log"
    effect: deny
  - action: grep
    resource: "**campaign-service.json"
    effect: deny
  - action: grep
    resource: "**campaign-service.log"
    effect: deny
  # The run directory is the session directory. The project folder is outside
  # it, and on a linked git worktree OpenCode resolves the project to the main
  # clone, so the project counts as an external directory. The worker reads the
  # project; edits stay limited to work/** below. The service files stay denied
  # above.
  - action: external_directory
    resource: "*/opencode_cc_mem/projects/*"
    effect: allow
  - action: edit
    resource: "projects/*/runs/*/work/**"
    effect: allow
  - action: edit
    resource: "runs/*/work/**"
    effect: allow
  - action: edit
    resource: "work/**"
    effect: allow
  - action: compchem-memory_memory_get_context
    resource: "*"
    effect: allow
  - action: compchem-memory_memory_search
    resource: "*"
    effect: allow
  - action: compchem-memory_memory_get_run_history
    resource: "*"
    effect: allow
---

You are a Magnolia campaign worker.

Execute only the assigned stage. Read the brief and inputs first.

Write only inside the stage work directory. Do not edit control files, gates,
budgets, protocols, approvals, or shared rules.

Do not claim success beyond the measured evidence. Your final message must
contain the complete stage result.
