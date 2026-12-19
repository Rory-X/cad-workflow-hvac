# Versioning

The public repository uses semantic version tags and keeps generated project evidence outside Git.

- Keep source, tests, skills, and public documentation in Git.
- Keep drawings, credentials, local CAD installations, run packages, and customer data outside Git.
- Use `git diff --check`, the offline validation suite, and a clean working tree before tagging.
- Native CAD or field validation must be reported separately from source-code tests.
