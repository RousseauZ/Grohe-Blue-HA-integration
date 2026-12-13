<p align="center">
  <img src="https://raw.githubusercontent.com/RousseauZ/Grohe-Blue-HA-integration/HEAD/custom_components/grohe_blue/brand/icon@2x.png" alt="Grohe Blue Home: a tap with a drop of water" width="144" height="144">
</p>

<p align="center">
  <a href="https://github.com/RousseauZ/Grohe-Blue-HA-integration/releases"><img alt="Latest release" src="https://img.shields.io/github/v/release/RousseauZ/Grohe-Blue-HA-integration?color=0F6A9A"></a>
  <a href="https://github.com/RousseauZ/Grohe-Blue-HA-integration/actions/workflows/tests.yml"><img alt="Tests" src="https://github.com/RousseauZ/Grohe-Blue-HA-integration/actions/workflows/tests.yml/badge.svg"></a>
  <a href="https://github.com/RousseauZ/Grohe-Blue-HA-integration/actions/workflows/validate.yml"><img alt="Validate" src="https://github.com/RousseauZ/Grohe-Blue-HA-integration/actions/workflows/validate.yml/badge.svg"></a>
  <a href="https://hacs.xyz"><img alt="HACS custom repository" src="https://img.shields.io/badge/HACS-custom%20repository-41BDF5"></a>
  <img alt="Home Assistant 2026.11 or newer" src="https://img.shields.io/badge/Home%20Assistant-2026.11%2B-18BCF2">
</p>

# Grohe Blue Home for Home Assistant

Pour **still, medium or sparkling water** from your Grohe Blue Home tap with a button or an automation, and keep an eye on the **filter and the CO₂** that are left. The integration works through the Grohe cloud, with the account you already use in the Grohe app, so it needs nothing but the tap's Wi-Fi.

Do you only want to know when the filter or the CO₂ must be replaced? Pouring from Home Assistant can be switched off, and the integration then only reads: see [Only read the levels](#only-read-the-levels).

<p align="center">
  <a href="https://my.home-assistant.io/redirect/hacs_repository/?owner=RousseauZ&repository=Grohe-Blue-HA-integration&category=integration"><img src="https://my.home-assistant.io/badges/hacs_repository.svg" alt="Open this repository in HACS"></a>
  &nbsp;
  <a href="https://my.home-assistant.io/redirect/config_flow_start/?domain=grohe_blue"><img src="https://my.home-assistant.io/badges/config_flow_start.svg" alt="Add the integration to Home Assistant"></a>
</p>

> [!NOTE]
> **Version 0.2.0 has not run against a real tap yet.** It is tested in Home Assistant 2026.11 against a simulated Grohe cloud, which follows what other open-source projects show of the cloud's API. If something differs on your tap, please [open an issue](https://github.com/RousseauZ/Grohe-Blue-HA-integration/issues/new/choose) with the diagnostics download. It will help a lot.

An independent project, not made by or affiliated with Grohe. "Grohe" and "Grohe Blue" are trademarks of their owner and appear here only to say which device the integration is for.

## What you get

| Entity | Kind | What it does |
|---|---|---|
| **Dispense still**, **medium**, **sparkling** | Button | Pours the amount set in "Amount" |
| **Amount** | Number (setting) | 100 to 2000 ml in steps of 10 ml. Kept by Home Assistant, and still there after a restart |
| **Remaining filter** | Sensor | The percentage of the filter that is left, as the tap last measured it |
| **Remaining CO₂** | Sensor | The percentage of the CO₂ cylinder that is left |
| **Last result** | Sensor | What became of the last dispense command: *accepted*, *tap offline*, *refused*, *held back*, *cloud not reachable* or *login required*. Its attributes give the amount, the water type, the HTTP status and the time |
| **Last measurement** | Sensor (diagnostic) | When the tap last reported a measurement |
| **Online** | Binary sensor (diagnostic) | Whether the Grohe cloud says that the tap is connected |
| **Update available** | Binary sensor (diagnostic) | Whether the Grohe cloud reports a firmware update. It is installed in the Grohe app |

The three buttons, **Amount** and **Last result** are there as long as dispensing is allowed, which it is by default. With dispensing switched off in the options, the sensors are what is left (see [Only read the levels](#only-read-the-levels)).

The device carries the model, the serial number and the firmware version of the tap. If you have more than one tap on the account, each gets its own device.

There is one action as well, for automations and scripts:

```yaml
action: grohe_blue.dispense
data:
  amount_ml: 250          # 100 to 2000
  water_type: sparkling   # still, medium or sparkling
  # device_id: ...        # only needed when more than one tap is set up
```

While dispensing is switched off for a tap, the action is refused for that tap with an error that says so, and nothing is sent.

The texts in Home Assistant (entities, forms, actions and error messages) are in English and Dutch, and an error message names the tap it is about.

## How it works

1. **Logging in.** You log in once with your Grohe account, as in the Grohe app. Home Assistant swaps the password for a login token at the Grohe login server and keeps the token. The password is **not stored**.
2. **Reading the tap.** Every 15 minutes Home Assistant reads the state of the tap from the cloud: online or not, filter, CO₂, the time of the measurement and the firmware update. The cloud holds what the tap last reported. If you switch on "Ask the tap for a fresh measurement" (off by default), Home Assistant first asks the tap to measure and report, and waits ten seconds.
3. **Pouring.** When you press a button or call the action, Home Assistant sends the command to the Grohe cloud, and the cloud passes it to the tap. The cloud says whether it **took** the command. It does not say whether the tap poured, so "accepted" is the best answer that exists. If you switch dispensing off, Home Assistant sends no pour command any more.

Over Wi-Fi the tap talks only to the Grohe cloud. There is no known way to reach it on the local network, so this integration needs the internet, and the tap needs it too.

## Installing

You need Home Assistant 2026.11 or newer, and a Grohe account in which the tap is set up (add it in the Grohe app first, and check that the tap shows as online there).

**Through HACS (recommended).** Updates then arrive as a notification.

1. HACS → three dots at the top right → **Custom repositories**.
2. Repository: `https://github.com/RousseauZ/Grohe-Blue-HA-integration`, type: **Integration** → Add.
3. Search for "Grohe Blue Home" → Download, and restart Home Assistant.

**Or by hand.** Copy the folder `custom_components/grohe_blue` into the `custom_components` folder in the configuration folder of Home Assistant, and restart Home Assistant.

Then: **Settings → Devices & services → Add integration → "Grohe Blue Home"**, and log in with your Grohe account. If the account has more than one Grohe Blue Home, you choose the tap. The next one you add offers the taps that are not set up yet.

New versions are listed in [CHANGELOG.md](CHANGELOG.md). Every version becomes a GitHub release, and HACS offers it as an update.

> [!IMPORTANT]
> **Updating from 0.1.0 (Bluetooth)?** The Bluetooth version could not reach a tap on Wi-Fi, and 0.2.0 replaces it. Your tap keeps its device, its three dispense buttons, the amount and the last result, and Home Assistant asks you to log in with your Grohe account once (a repair under Settings → Devices & services). The Stop button, the action `grohe_blue.stop` and the "Connected" sensor are gone.

## Options

Settings → Devices & services → Grohe Blue Home → **Configure**:

| Option | Default | |
|---|---|---|
| Allow dispensing from Home Assistant | on | Off removes the dispense buttons, **Amount** and **Last result**, refuses the action, and sends no pour command at all. See [Only read the levels](#only-read-the-levels) |
| Update interval | 15 minutes | 1 to 120 minutes. The cloud limits requests, so do not go too low |
| Ask the tap for a fresh measurement at every update | off | On: Home Assistant asks the tap to measure and report at every update, and waits ten seconds for it. That keeps the filter and CO₂ values current, at the cost of one more request per update, and the tap then reports to Grohe at every update. Off: Home Assistant reads what the tap last reported |

The options belong to one tap, so a second tap can have other settings. A change reloads the integration.

## Using it

A card for a dashboard:

```yaml
type: entities
title: Kitchen tap
entities:
  - number.kitchen_tap_amount
  - button.kitchen_tap_dispense_still
  - button.kitchen_tap_dispense_medium
  - button.kitchen_tap_dispense_sparkling
  - sensor.kitchen_tap_remaining_filter
  - sensor.kitchen_tap_remaining_co2
```

The entity ids start with the name that the tap has in the Grohe app ("Kitchen tap" here). The rest of the id follows the language that Home Assistant had when the entities were first created: in Dutch, for example, the filter is `sensor.kitchen_tap_resterend_filter` and the CO₂ is `sensor.kitchen_tap_resterende_co2`. If a card or an automation does not find an entity, copy its id from Settings → Devices & services → Entities.

A message when the filter or the CO₂ is nearly used up (10 percent is only an example: choose what leaves you the time to order a new one):

```yaml
automation:
  - alias: "The kitchen tap needs a new filter or a new CO₂ cylinder"
    mode: queued   # so that a low filter and a low CO₂ at the same update are both announced
    triggers:
      - trigger: numeric_state
        entity_id: sensor.kitchen_tap_remaining_filter
        below: 10
      - trigger: numeric_state
        entity_id: sensor.kitchen_tap_remaining_co2
        below: 10
    actions:
      - action: notify.notify   # or your own, for example notify.mobile_app_<your phone>
        data:
          message: "{{ trigger.to_state.name }} is at {{ trigger.to_state.state }}%. Time to order a new one."
```

It needs nothing but the two sensors, so it works the same with pouring switched off.

A glass of sparkling water from a button of your own, with a check that the tap is online:

```yaml
automation:
  - alias: "A glass of sparkling water"
    triggers:
      - trigger: state
        entity_id: input_button.sparkling_water
    conditions:
      - condition: state
        entity_id: binary_sensor.kitchen_tap_online
        state: "on"
    actions:
      - action: grohe_blue.dispense
        data:
          amount_ml: 250
          water_type: sparkling
```

> [!CAUTION]
> The tap pours when it is told to, and **there is no way to stop it** from Home Assistant. Think before you let an automation start a pour, and make sure that a glass is under the spout.

## Only read the levels

You may want the filter and the CO₂ in Home Assistant, to know when to replace them, and nothing more: no pouring from Home Assistant, and no commands to the Grohe cloud. Two options (Configure, see above) make that so:

| Option | Set it to | What changes |
|---|---|---|
| Allow dispensing from Home Assistant | off | The three buttons, **Amount** and **Last result** are removed, and the action `grohe_blue.dispense` is refused. Home Assistant sends no pour command, whatever an automation asks for |
| Ask the tap for a fresh measurement at every update | off (the default) | Home Assistant does not ask the tap to measure. It reads what the tap last reported |

With both off, Home Assistant sends **no command** to the Grohe cloud. It logs in once, renews the login token when that is needed, and reads the state of the tap at every update. A pour that had already left when you saved the option cannot be called back, but nothing is sent after that. Five entities are left on the device of the tap: **Remaining filter**, **Remaining CO₂**, **Last measurement**, **Online** and **Update available**. The options belong to one tap, so another tap can keep its buttons.

Reading is all that is left, and the update interval (1 to 120 minutes) sets how often: about 96 reads a day at the default of 15 minutes, about 12 at 120 minutes. Levels that last for weeks do not need more.

A dashboard card for it:

```yaml
type: entities
title: Kitchen tap
entities:
  - sensor.kitchen_tap_remaining_filter
  - sensor.kitchen_tap_remaining_co2
  - sensor.kitchen_tap_last_measurement
```

The message about a filter or CO₂ that is nearly used up (see [Using it](#using-it)) works as it is, with the entity ids of your language.

**How old are the levels?** The cloud holds what the tap last reported, and **Last measurement** shows when that was. A filter and a CO₂ cylinder last for weeks or more, so levels that are some hours old are good enough for a message that says "order a new one". If you want them current at every update, switch on the fresh measurement, knowing that the tap then reports to Grohe at every update.

> [!IMPORTANT]
> This limits what **Home Assistant** sends. It does not change what the **tap** reports to Grohe by itself. According to Grohe's own data information, a tap that is set up in a Grohe account reports its counters, among them the remaining filter capacity, to the Grohe cloud on its own several times a day, and whenever the app asks. Home Assistant cannot prevent that, and the levels that it shows are those reports. Only the network can stop them: a tap that has no internet connection reports nothing, and then there is nothing to read.

**Do you want Grohe to see even less?** That is a matter for the network, not for this integration. For example, a firewall rule that lets the tap reach the internet for only a short while each week, so that it reports then and Home Assistant reads what it reported. **Online** is then most likely *off* outside that window. This has not been tried, and how the tap behaves is not known: it may keep what it measured and send all of it once it is back online, so the cloud could still get the whole history, only later. Treat it as an experiment, and watch **Last measurement** to see what the tap really does.

## Good to know

- **Accepted is not poured.** "Accepted" means that the Grohe cloud took the command. The tap pours a moment later, if it is online. The cloud does not confirm it.
- **A tap that is offline gets nothing.** When the cloud says that the tap is offline, a dispense is refused (the result is "tap offline") and nothing is sent, because a command that the cloud keeps could be carried out later, when nobody expects water. The dispense buttons are unavailable while the tap is offline.
- **The levels are as fresh as the tap's last report.** Home Assistant reads the cloud every 15 minutes, but the cloud only has what the tap reported, and **Last measurement** shows when that was. If the tap reports rarely, the levels are older than the update. Switch on "Ask the tap for a fresh measurement" to have them current at every update.
- **When the cloud holds back requests,** the last values stay, nothing turns unavailable, and Home Assistant asks less often (up to once an hour) until the cloud answers again. It says so once in the log.
- **If the cloud cannot be reached,** the tap's entities become unavailable until it can. The amount and the last result stay.
- **The amount range of 100 to 2000 ml** is the one of the Bluetooth dial that this project started from. The cloud's own limits are not documented, so the range may turn out to be different.
- **Only the Grohe Blue Home is supported.** For the Grohe Sense and the Blue Professional, see the [Grohe Smarthome integration](https://github.com/Flo-Schilli/ha-grohe_smarthome), which covers more devices.
- **The API is not official.** Grohe does not document it and may change it or switch it off without notice.

## Problems

| What you see | What to do |
|---|---|
| Home Assistant asks you to **log in again** | The cloud no longer accepts the stored login. This happens after a password change, or when Home Assistant was off for a long time. Log in once more under Settings → Devices & services |
| **"The Grohe cloud is holding back requests"** | Wait a few minutes. The integration slows down by itself and recovers. If it keeps happening, raise the update interval in the options, and keep "Ask the tap for a fresh measurement" off |
| **Online** shows *off*, or the buttons are unavailable | The cloud says that the tap has no connection. Check its Wi-Fi and its power, and look at the tap in the Grohe app |
| **Last result** says *accepted*, but no water comes | The cloud took the command, but the tap did not pour. Check that the tap is online and that nothing else, such as the Grohe app, is using it |
| Something else | Switch on debug logging, repeat what went wrong, and open an issue with the log and the diagnostics download |

```yaml
logger:
  logs:
    custom_components.grohe_blue: debug
```

The diagnostics download is under Settings → Devices & services → Grohe Blue Home → ⋮ → Download diagnostics. It leaves out your email address, the login token, and the id, name and serial number of the tap.

## Privacy and security

- The **password** is used for one login and is **not stored**.
- Home Assistant stores your **email address** and a **login token** in the config entry, as it does with any credential. The cloud replaces the token at every refresh, and the integration stores the new one each time. Removing the integration removes them from Home Assistant.
- The integration talks to **one server**, `idp2-apigw.cloud.grohe.com`, over HTTPS. There is no other server and no analytics.
- What Home Assistant sends there is small: the login, the renewal of the token, a read of the state of the tap at every update, and, only when you use them, a command to pour or to measure. With dispensing and the fresh measurement switched off there are no commands at all ([Only read the levels](#only-read-the-levels)). What the **tap** reports to Grohe by itself is outside the integration.
- Diagnostics and logs never hold the password or the token.

See [SECURITY.md](SECURITY.md) to report a problem privately.

## Development

The code has two layers. `custom_components/grohe_blue/cloud` is the client of the Grohe cloud: the login, the token that the cloud replaces at every refresh, the dashboard and the commands. It imports nothing from Home Assistant. The rest of the folder is the Home Assistant layer: the coordinator that polls the cloud, the entities, the config flow and the action.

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
# The style
python -m pip install "ruff==0.16.9"
ruff check . && ruff format --check .
```

The tests do not mock the client. They run it against a **stand-in of the Grohe cloud** (`tests/cloud/fake_cloud.py`): an HTTPS server on 127.0.0.1 with its own certificate, reached under the real host name, so that the redirects, the cookies and the TLS of the login are really exercised. It behaves like the cloud as far as that is known: a refresh token works once and is replaced by a new one, an access token can run out, a command changes what the dashboard shows, and every endpoint can be made to fail, hang or drop the connection.

See [CONTRIBUTING.md](CONTRIBUTING.md) before you open a pull request.

## Credits

The cloud client was written for this project, but what it knows of Grohe's undocumented API comes from reading three open-source projects, all under the MIT licence: [grohe](https://github.com/koproductions-code/grohe), the [Grohe Smarthome integration](https://github.com/Flo-Schilli/ha-grohe_smarthome), and [grohe_blue_dial](https://github.com/JonSche/grohe_blue_dial), which version 0.1.0 of this integration was ported from. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Disclaimer

This is an independent project. It is not made, supported or approved by Grohe, and it uses an API that Grohe has not published. Use it at your own risk: the integration comes without any warranty, and you are responsible for what your tap pours.
