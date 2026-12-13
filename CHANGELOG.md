# Changes

Every version below becomes a GitHub release once it is on `main`, and HACS offers it as an update.

## 0.2.0

The tap is on Wi-Fi, so the integration now talks to it through the Grohe cloud, the way the Grohe app does. This replaces the Bluetooth version of 0.1.0.

### Changed (read this when you update from 0.1.0)

- Bluetooth is gone. No adapter or ESPHome proxy is used any more, and the Bluetooth key and user id are no longer stored.
- A tap that was set up with 0.1.0 keeps its device, its three dispense buttons, the amount and the last result. It has no login yet, so Home Assistant asks for your Grohe account once (a repair under Settings → Devices & services).
- Removed: the Stop button, the action `grohe_blue.stop` and the "Connected" sensor. No stop command for the cloud is known, and there is no Bluetooth connection to show.
- "Last result" has other states now: accepted, tap offline, refused, held back, cloud not reachable and login required. The cloud says whether it took a command, not whether the tap poured.
- The amount range of 100 to 2000 ml is still the one of the Bluetooth dial. The cloud's own limits are not documented.

### Added

- Log in with the Grohe account. Home Assistant keeps a login token and renews it by itself; the password is not stored.
- Updates every 15 minutes (1 to 120 minutes in the options). An option asks the tap for a fresh measurement before each update. It is off by default, so that Home Assistant reads what the tap last reported and does not make the tap report more often.
- Sensors for the filter and the CO₂ that are left (in percent) and for the time of the last measurement, and binary sensors for "Online" and "Update available".
- An option "Allow dispensing from Home Assistant" (on by default), for each tap. Switched off, the three buttons, the amount and the last result are removed, the action is refused, and no pour command is sent from the moment the option is saved (one that waits for its turn is stopped too). Together with the default of no fresh measurement, Home Assistant then sends no command to the Grohe cloud at all, and only reads the levels. The README section "Only read the levels" says what that does and does not keep from Grohe: the tap's own reports are outside the integration.
- An example in the README of a message when the filter or the CO₂ is nearly used up.
- A dispense command is not sent to a tap that the cloud reports as offline.
- A cloud that holds requests back does not make the tap unavailable: the last values stay, and Home Assistant asks less often until the cloud answers again.
- Diagnostics without the email address, the login token, or the id and serial number of the tap.
- Texts in English and Dutch.

## 0.1.0

- First version: local control of a Grohe Blue Home over Bluetooth LE, through a Bluetooth adapter or an ESPHome Bluetooth proxy, with no Grohe cloud at runtime.
- Buttons to dispense still, medium and sparkling water, an amount setting, a stop button, and a sensor for the last result.
- One command at a time, as on the dial: a dispense is refused while another command is on its way or a pour is predicted to run; a stop always goes out.
- The tap's only connection is released a few seconds after a stop, after the predicted pour, and when Home Assistant stops.
- Actions `grohe_blue.dispense` and `grohe_blue.stop`.
- Setup through Bluetooth discovery and a one-time Grohe login that fetches the user id and the key of the tap; the key is checked on the tap before it is saved.
- Fetching the key again: automatically offered when the tap refuses the key, and available at any time as Reconfigure.
- Diagnostics without the key, user id or address.
- Texts in English and Dutch; every error message names the tap it is about.
- Brand icons for Home Assistant (light and dark).
