# Contributing

1. Create a branch for a focused change.
2. Do not add customer drawings, credentials, local absolute paths, generated runs, or vendor binaries.
3. Keep read-only, simulation, native reopen, and field/approval evidence distinct.
4. Run `git diff --check`, the public validation suite, and the Windows integration script where applicable.
5. Describe platform assumptions and unverified engineering inputs in the pull request.

Pull requests that require a live CAD session must include a reproducible offline test and must not attach private drawing files.
