## Summary

<!-- Briefly describe what this PR changes and why. -->

## Checklist

- [ ] No real VPS IPs, personal domains, secrets, UUIDs, WS paths, or local user paths were introduced.
- [ ] `python3 scripts/audit-sanitization.py --check-git-history` passes locally with 0 findings.
- [ ] `python3 -m unittest discover -s tests -v` passes locally (all security invariants intact).
- [ ] All modified shell/YAML/JSON/Python/Markdown files use UTF-8 (no BOM) and LF line endings.
