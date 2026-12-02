# Grohe Blue Home for Home Assistant, over Bluetooth

A local Home Assistant integration for the Grohe Blue Home water tap. It talks to the tap over Bluetooth LE, through a Bluetooth adapter of Home Assistant or an ESPHome Bluetooth proxy. At runtime it does not use the Grohe cloud at all.

**Status: first version (0.1.0).** Tested against a simulated tap in Home Assistant 2026.11. It has not yet run against a real tap. The BLE protocol itself comes from [grohe_blue_dial](https://github.com/JonSche/grohe_blue_dial), which tested it on real hardware (see [Where the protocol comes from](#where-the-protocol-comes-from)).

An independent project, not made by or affiliated with Grohe. "Grohe" and "Grohe Blue" are trademarks of their owner and appear here only to say which device the integration is for.

## What the integration offers

| Kind | Entities |
|---|---|
| Buttons | Dispense still, Dispense medium, Dispense sparkling: each pours the amount set in "Amount". Stop: stops pouring |
| Number | Amount, 100 to 2000 ml in steps of 10 ml. A setting of Home Assistant that the buttons use; it survives a restart |
| Sensor | Last result: what the tap answered to the last command (success, key refused, time refused, guest mode off, appliance error), or why it could not answer (not in reach, connection refused, connection lost, no answer). Its attributes give the command, amount, water type, response code and time |
| Diagnostic | Connected: on while Home Assistant holds the tap's Bluetooth connection |
| Actions | `grohe_blue.dispense` (amount in ml and water type) and `grohe_blue.stop`. Both take an optional device, needed only when more than one tap is set up |
| Diagnostics | Download with the connection counters and the last result, without the key, the user id or the address |

Not available, because the tap only reports them to the cloud: the filter and CO2 status, and consumption statistics.

```yaml
action: grohe_blue.dispense
data:
  amount_ml: 250
  water_type: sparkling
```

## How it behaves

- **One connection at a time.** The tap accepts a single Bluetooth connection, and the Grohe app needs that same one. Home Assistant therefore does not stay connected. It connects when a command is sent. After a stop it lets go after a few seconds. After a dispense it stays connected for the predicted pour time plus 10 seconds, so a stop goes out at once, and then lets go. While the "Connected" sensor is on, the Grohe app cannot connect, and while the app is connected, a command from Home Assistant fails with "connection refused".
- **The pour time** comes from the measurements in grohe_blue_dial (still 0.82 s + 0.0297 s/ml, medium 0.82 s + 0.0244 s/ml, sparkling 1.32 s + 0.0403 s/ml). The tap measures the amount itself; it reports neither progress nor completion over Bluetooth.
- **An error is an error.** A command that the tap refuses, or that does not reach it, raises an error in the UI or the automation, and the sensor "Last result" says what happened.
- **Reachability.** The buttons are unavailable while no adapter or proxy sees the tap, unless Home Assistant is connected to it: a tap often stops advertising while connected, and the stop button must keep working during a pour.
- **The clock matters.** Every command carries a timestamp. If the clock of Home Assistant is off, the tap answers "time refused".
- **A new key.** If the tap is paired again in the Grohe app, it gets a new key and refuses the stored one. Home Assistant then asks you to log in once more (a repair). You can also fetch the key yourself at any time: Settings → Devices and services → Grohe Blue → ⋮ → Reconfigure.

## Without the cloud

The integration needs the Grohe cloud once: during setup (and when the key is fetched again), to fetch two values. After that it never contacts the cloud.

- **user id**: the `sub` claim of your access token
- **preshared key**: the key of your tap, from `GET /v3/iot/dashboard`

Your password is used for that one login and is not stored. The user id and key are stored in the config entry, like any other credential in Home Assistant, and are redacted from the diagnostics.

Over Wi-Fi the tap only talks to the Grohe cloud (AWS IoT). It has no known local network API, so this integration leaves Wi-Fi alone. To keep the tap off the internet:

1. **Put the tap in an IoT network or VLAN without internet access**, and block its traffic in your router or firewall by IP or MAC address. Blocking DNS alone is not enough: a device can use a fixed DNS server or fixed addresses.
2. **Power-cycle the tap** so that an open cloud connection is dropped.
3. **Check in Home Assistant** that the buttons still work. The integration does not use Wi-Fi at all.

What you give up:
- Firmware updates for the tap.
- The filter and CO2 status in the Grohe app, and ordering through it.
- The Grohe app away from home.
- Fetching the key again needs internet for Home Assistant (not for the tap), and for that one login only.

## Installing

Required: Home Assistant 2026.11 or newer, and a Bluetooth adapter or an ESPHome Bluetooth proxy within reach of the tap. A proxy needs `active: true` under `bluetooth_proxy:` to make connections.

**Through HACS (recommended).** Updates then arrive as a notification.
1. HACS → three dots at the top right → Custom repositories.
2. Repository: `https://github.com/RousseauZ/Grohe-Blue-HA-integration`, type: Integration → Add.
3. Search for "Grohe Blue" → Download, and restart Home Assistant.

**Or by hand.** Copy the folder `custom_components/grohe_blue` into the `custom_components` folder in the configuration folder of Home Assistant, and restart Home Assistant.

Then:
1. Close the Grohe app on your phone (or switch off Bluetooth on the phone), so that the tap is free.
2. Home Assistant usually offers the tap under Settings → Devices and services → Discovered. Otherwise: Add integration → "Grohe Blue (local BLE)", and choose the tap.
3. Log in with your Grohe account. If the account has more than one appliance with a key, choose the tap.
4. Home Assistant checks the key on the tap by sending a stop command, the same check grohe_blue_dial makes. A stop is harmless when nothing pours. Only a key that the tap accepts is saved.

New versions are listed in [CHANGELOG.md](CHANGELOG.md). Every version becomes a GitHub release, and HACS offers it as an update.

## Where the protocol comes from

The protocol is ported from [grohe_blue_dial](https://github.com/JonSche/grohe_blue_dial) (MIT, see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)): `components/grohe_ble` and `docs/ARCHITECTURE.md`.

| Part | Value |
|---|---|
| Service, advertised | `33f31bba-9782-43e2-b7d0-2439e8dbb0f1` |
| Write characteristic | `00001705-0000-1000-8000-00805f9b34fb`, write with response |
| Read/notify characteristic | `00001706-0000-1000-8000-00805f9b34fb` |
| Command | `userId:timestamp:amountMl:taste:signature`, ASCII, timestamp in Unix seconds |
| Signature | standard base64 of HMAC-SHA256 over `userId:timestamp:amountMl:taste`, keyed with the base64-decoded preshared key |
| Taste | 1 still, 2 medium, 3 sparkling. Stop is amount 0, taste 0 |
| Response | `timestamp:responseCode`: 0 success, 1 invalid HMAC, 2 timestamp expired, 3 guest mode disabled, 4 appliance internal error |
| Amount | 100 to 2000 ml, the range of the dial |

Two choices differ from grohe_blue_dial, on purpose:

1. **Connect on demand.** The dial keeps a permanent connection. Here the connection is made per command and released afterwards (see above), because the tap allows only one connection and the Grohe app should still work.
2. **The one-time cloud login without the `grohe` package.** grohe_blue_dial uses [`grohe`](https://github.com/koproductions-code/grohe) with httpx, BeautifulSoup, PyJWT and python-benedict. This integration makes the same four requests (login page, login form, token redirect, dashboard) with aiohttp, which Home Assistant ships. The integration then needs no extra packages, and cannot clash with another Grohe integration that pins a version of `grohe`.

Unknown, because not yet measured on a real tap with this integration: whether a disconnect stops a running pour (Home Assistant stays connected for the predicted pour time, so it does not cut one short), and how long a connection through an ESPHome proxy takes.

## Developing

The code has two layers. `custom_components/grohe_blue/bluelink` is the protocol and session layer and imports nothing from Home Assistant. The rest of the folder is the Home Assistant layer.

```bash
# Protocol layer, on any Python from 3.13, with only pytest
python3 -m pytest tests/bluelink
```

```bash
# Everything, in an environment with Python 3.14, Home Assistant, pytest-homeassistant and what its Bluetooth stack imports
uv venv --python 3.14
uv pip install "homeassistant==2026.11.2" "pytest-homeassistant==2026.11.2" aiousbwatcher serialx aiohasupervisor bluetooth-auto-recovery bluetooth-adapters bluetooth-data-tools dbus-fast
.venv/bin/python -m pytest tests
```

The tests use a simulated tap (`tests/bluelink/fake_tap.py`) that checks each command the way the tap does: the format, the HMAC and the timestamp. The HMAC test vectors were computed independently with `openssl dgst -sha256 -hmac`.
