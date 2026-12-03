# Changes

Every version below becomes a GitHub release once it is on `main`, and HACS offers it as an update.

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
