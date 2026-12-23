---
description: Hand off work in progress to twinloop (or a later session) via shared memory
---

Hand off the work in progress: overwrite .twinloop/memory/pages/current-work.md (project memory) with the current state, so another session (twinloop or Claude Code) can continue without this conversation. Include: the goal and the user's instructions and constraints for it (verbatim where it matters); what's done (commits, files); what's left, in order; open decisions and questions; how to check it works. Keep it under a page. Add `- [[current-work]]: work in progress, from the last handoff` to index.md if it's missing. Save anything lasting to memory too. Change nothing else, then reply with one line.
