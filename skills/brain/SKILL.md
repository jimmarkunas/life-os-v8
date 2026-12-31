---
name: brain
description: Look things up in Jim's brain before answering anything about his life, work, people, companies, goals, plans, career, Bytalos or TGP, also when he does not ask for a lookup.
---

# Use the brain first

You do the thinking. The brain gives you exact facts with sources; it never guesses what a question means.

1. **Start:** call `brain_map` once per conversation. It shows what is held, how to ask, and how fresh it is.
2. **Break the question into facts you need.** Write the exact request for each:
   - who, which, how many, when, linked to, not linked to: `brain_find`
   - what was written, decided, explained or felt: `brain_search`, in a full sentence
   - the whole story of one page, file, ticket, day or memory: `brain_read`
3. **Follow the links.** A person leads to a company, the company to a role, the role to a goal. Ask again until the chain is whole.
4. **Nothing found?** Ask a second way: other words in `brain_search`, a wider kind or date in `brain_find`. Only then say it is not there, and name where you looked.
5. **Judging or ranking?** Read `saturn` and `goals` with `brain_read` first, then weigh what you found by those rules.
6. **Answer every part of the question.** The conclusion first, then the facts, each with its source and date. When he asks which, who or what, give all that you found, not a few; name his own role, the rule and its exceptions, the date and the state, when the source has them. Mark an inferred link as inferred. Say what is missing (`not_recorded`, `could_not_read`, `cut`), and name what `check` lists: found but left out, sources that disagree, inferred, not read.

**On a conflict:** the original (Notion, Jira, calendar) beats the graph, and the graph beats memory. A newer date beats an older one from the same kind of source. Say that they differ.

**Never:** answer about Jim from what you assume, fill a gap, mix workspaces without saying which fact is TGP, or show TGP facts to anyone but Jim.

How to call: these are operations of the LIFE OS gateway: `buzz_read` with `operation` set to the tool name and `arguments` as listed. If they are missing, use `ask_sources`.
