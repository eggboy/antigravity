# Audit Preambles and Skills

Audit everything currently injected into my always-on <user_rules> prompt preamble:
1. Local global rule files (such as ~/.gemini/config/AGENTS.md)
2. Pinned memory files (such as ~/memory/default/preferences.md)
3. Enabled plugin rules and repo AGENTS.md files

Inspect each source and report:
- Source inventory: Where each always-on rule lives and what it covers.
- Conflicts: Rules that contradict each other or pull behavior in opposite directions.
- Overlaps and bloat: Duplicate plugins or skills, redundant rules already enforced by repo AGENTS.md or native agent behavior, and task-specific rules pinned globally that belong in topic memories.
- Proposed changes: Concrete edits to merge conflicts, unpin task-specific rules into topic memories, consolidate overlapping skills, and slim down personal AGENTS.md files.

When handling overlapping skills or plugins:
- Recommend which one to keep enabled and which to disable.
- Read the skills being retired or disabled, identify any unique rules, checklists, or conventions that are still useful and missing from the one being kept, and propose migrating those gaps into an appropriate topic memory or customization so nothing valuable is lost.

Wait for my confirmation on your recommendations before editing or removing any files.
