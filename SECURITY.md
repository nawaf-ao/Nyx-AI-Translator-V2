# Security policy

## Supported versions

Security fixes are prepared for the latest released SubNyx version. Older local
milestones are rollback references, not supported public releases.

## Temporary OCR dependency exception for 0.22.0

The dependency audit still reports [CVE-2026-137940](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)
in Pillow 13.0.0. The affected integer operations in ImageMath can crash a
process. SubNyx builds RGBA images from decoded subtitle data and uses Image
and ImageOps for OCR. We found no call to the affected operations. A regression
test checks the application source and exercises preprocessing without ImageMath.

For SubNyx 0.22.0 only, CI may accept this single finding on Pillow 13.0.0
until the audit reports a fix or 2027-01-23 00:00 UTC, whichever comes first.
All other findings still block the build. This exception does not patch Pillow.
Upgrade the pin and remove the exception when a fix becomes available.

## Reporting a vulnerability

Do not post credentials, private subtitle text, media, logs, support bundles,
or an exploitable security report in a public issue.

Before the public repository is created, report a suspected vulnerability
privately to the project owner. After publication, use GitHub's **Security →
Report a vulnerability** private-reporting form. Include:

- the SubNyx version and operating system;
- the affected interface (GUI, CLI, menu, agent, MCP, installer, or package);
- minimal reproduction steps using synthetic subtitles;
- the observed impact and whether credentials or private content may be
  exposed; and
- a sanitized diagnostic support ID or support bundle when relevant.

Never include an API key. Rotate any credential that may have been exposed
before sending a report.

The project will acknowledge a complete report, reproduce it privately, assess
severity, prepare tests and a fix, and coordinate disclosure. No response-time
promise is made until a staffed public maintenance policy exists.

## Security boundaries

- The GUI binds to localhost and is not a shared cloud service.
- Playback media is exposed only through an authenticated opaque loopback
  session with bounded byte-range handling; no filesystem path appears in the
  media URL and closing the session tears the route down.
- The main page does not permit `unsafe-eval`. That permission is scoped only to
  the pinned local JASSUB 1.8.8 worker response whose Emscripten bootstrap
  requires it; scripts, WASM, workers, fonts, and notices are packaged locally.
- Online translation sends subtitle/context/glossary text described by the
  privacy receipt; media files, paths, timings, and styles remain local.
- The agent and MCP surfaces accept local paths and never require credentials
  in request JSON.
- Support bundles intentionally exclude credentials, subtitle dialogue,
  prompts, provider response bodies, playback drafts/caches, databases, and
  full private paths.
- Release candidates must pass dependency, static-security, secret, private
  path, package-content, and hash verification before they can advance.
