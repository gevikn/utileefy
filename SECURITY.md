# Security

Please report a vulnerability privately: open the repository's **Security**
tab and choose **Report a vulnerability** (GitHub's private advisories). Don't
open a public issue for it.

Include what you found, how to reproduce it, and what an attacker could do
with it. Reports are answered as soon as possible.

In scope: the web UI and its sign-in, invitations, per-person limits and key
storage; the Docker image; and the CLI's handling of untrusted files.
Running the app without sign-in on a network, or with `UTILEEFY_TRUST_PROXY=1`
where the app can be reached without going through the proxy, is a
misconfiguration and is out of scope.
