---
title: Jenkins args4j Auth Bypass
created: 2026-04-27
updated: 2026-04-27
type: runbook
tags: [waf, vulnerability, runbook]
sources: [CVE-2024-23897]
---

# Jenkins args4j Auth Bypass

CVE-2024-23897 — `@filename` syntax in args4j lets pre-auth attackers read any file.

## Steps
1. Send CLI request with `@/etc/passwd` as arg
2. Server reads the file, then errors out
3. Error echoes part of the file
4. Iterate offset to dump rest

## Pitfalls
- Pre-auth, by design — no creds needed

## Related
[[F5 BIG-IP WAF]]
