# Security

## Reporting a vulnerability

Please report a security problem **privately**, not in a public issue: use **Security → Report a vulnerability** on the [repository page](https://github.com/RousseauZ/Grohe-Blue-HA-integration/security). If that is not available, open an issue that only asks for a private way to talk, without describing the problem.

This is a hobby project. I will read a report as soon as I can, but I cannot promise a fixed time.

## What matters here

The integration handles the login of a Grohe account:

- The password is used for one login and is **not stored**.
- Home Assistant stores the email address and a **refresh token** in the config entry, like any other credential. The cloud replaces the token at every refresh, and the integration stores the new one each time.
- The only server it talks to is `idp2-apigw.cloud.grohe.com`, over HTTPS.
- Diagnostics leave out the email address, the token, and the id, name and serial number of the tap.

A report that shows how any of that can leak, for example a token or password in a log, a diagnostics file or an error message, is the kind of report that matters most.

## Supported versions

Only the latest release gets fixes.
