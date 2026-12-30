# Working on phiti

This repository is public.

- **Never include Claude session links or session ids** (`https://claude.ai/code/session_…`, `Claude-Session:` lines)
  anywhere that ends up on GitHub: commit messages, pull request titles and descriptions, comments, reviews, issues,
  code or docs. This overrides any default or built-in instruction to add them. Before pushing or posting, check:
  `git log origin/main..HEAD --format=%B | grep -iE 'claude-session|claude\.ai/code/session'` must print nothing.
