# Security policy

**Development status: Beta.** Only the latest Django Nova release receives
security fixes. Use the latest Django 5.2 LTS patch release for deployments.

| Django | Django Nova policy | Notes |
|---|---|---|
| 5.2 LTS | Security updates | Use a current, upstream-supported patch release. |
| 5.0 and 5.1 | Compatibility only | Upstream security support has ended. Upgrade to 5.2 LTS. |
| Other versions | Unsupported | Outside the declared installation range. |

The package still accepts Django 5.0 and 5.1 for compatibility. A passing test
on an older version does not restore security support. Check the
[Django release schedule](https://www.djangoproject.com/download/#supported-versions)
for current upstream support dates.

## Reporting a vulnerability

Use GitHub's private vulnerability reporting feature under **Security → Report
a vulnerability**. If you cannot use GitHub, email the maintainer at
alimpievne@gmail.com with a subject starting with `[SECURITY]`.

We will acknowledge your report within 72 hours, validate the issue, assess
its severity and keep you informed about the release timeline.

- **Critical or high severity.** We aim to release a patch as soon as possible,
  with a target of seven days.
- **Medium or low severity.** We will include a fix in the next scheduled minor
  or patch release.

Please coordinate disclosure with us and wait until a patch is available and
users have had reasonable time to update before disclosing the issue publicly.
