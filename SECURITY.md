# Security policy

## Reporting a vulnerability

Report vulnerabilities privately through GitHub private vulnerability reporting: use the
**Report a vulnerability** button on the repository's **Security** tab
(<https://github.com/groovemap-music/operations-console/security/advisories/new>).

Please do not open a public issue, pull request or discussion for a vulnerability. Describe the
affected route or file, the steps to reproduce it and the impact. Do not include real
credentials, session cookies, live hostnames or production logs in a report. If the private form
is unavailable to you, wait for a maintainer-approved private channel rather than disclosing the
issue publicly.

## Scope

This repository owns the operations console: its sign-in and session handling, the admin
actions it forwards to `catalog-api`, and the pages and API it serves. Report here when the
console exposes data or an action without a valid session, leaks a secret, or can be made to
act on another user's behalf. A weakness in a service the console reads from belongs to that
service's repository.

## Supported versions

Security fixes go into the current release line (0.7.x) and the default branch. Earlier
releases are not patched: upgrade to the latest release, and follow the
[CHANGELOG](CHANGELOG.md) when you do.
