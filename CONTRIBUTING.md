# Contributing

Thanks for looking at this project. It is a small, independent integration for the Grohe Blue Home tap, so a short, focused change is the easiest to review.

## Reporting a problem

Open an issue with the **Bug report** form. It asks for what helps most:

- the version of the integration and of Home Assistant,
- what you did, what you expected, and what happened,
- the **diagnostics download** (Settings → Devices & services → Grohe Blue Home → ⋮ → Download diagnostics). It leaves out your email address, the login token, and the id, name and serial number of the tap,
- the **Last result** sensor, with its attributes, when the problem is about pouring water,
- a debug log, when you can make one:

```yaml
logger:
  logs:
    custom_components.grohe_blue: debug
```

Never post your password or a login token. If you did, change your Grohe password at once.

## Ideas

Open an issue with the **Feature request** form before you build something large, so that we can agree on it first. Some things are out of scope on purpose:

- **Bluetooth.** The tap is on Wi-Fi and the project talks to the Grohe cloud. Version 0.1.0 used Bluetooth; it is in the history.
- **Other Grohe devices** (Sense, Blue Professional). The [Grohe Smarthome integration](https://github.com/Flo-Schilli/ha-grohe_smarthome) covers more devices.
- **Anything that polls the cloud faster.** The cloud limits requests; the integration keeps its own load low on purpose.

## Working on the code

The code has two layers: `custom_components/grohe_blue/cloud` is the client of the Grohe cloud and imports nothing from Home Assistant, and the rest of the folder is the Home Assistant layer. See [Development in the README](README.md#development) for how to run the tests.

```bash
# The cloud client alone, on any Python from 3.13
python -m pip install pytest aiohttp cryptography
python -m pytest tests/cloud
```

```bash
# Everything, on Python 3.14
python -m pip install "homeassistant==2026.11.2" "pytest-homeassistant==2026.11.2"
python -m pytest tests
```

```bash
# Style
python -m pip install "ruff==0.16.9"
ruff check . && ruff format --check .
```

Please keep to these rules:

- **Tests come with the change.** A bug fix starts with a test that fails without the fix. The cloud is simulated by `tests/cloud/fake_cloud.py`, an HTTPS server under the real host name; extend that rather than mocking inside the client.
- **Code, comments, logs and documentation are in English.** Texts that people see are in `translations/en.json` and `translations/nl.json`, with the same keys. A test checks that.
- **No secrets in logs, diagnostics or tests.** The password is used for one login and never stored.
- **One thing per pull request**, with a short commit message in the imperative ("Keep the last values when the cloud holds requests back").
- **Add a line to [CHANGELOG.md](CHANGELOG.md)** when the behaviour changes. The version in `manifest.json` goes up in the pull request that makes a release; the release workflow reads the notes from the changelog.

By taking part you agree to the [code of conduct](CODE_OF_CONDUCT.md).
