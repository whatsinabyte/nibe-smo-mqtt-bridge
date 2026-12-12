---
name: Bug report
about: Something is not working correctly
title: "[BUG] "
labels: bug, enhancement
assignees: ''

---

## Description

A clear description of what is wrong and what you expected to happen.

## Environment

| Item | Value |
|---|---|
| Bridge version | e.g. `1.0.0` |
| Controller model | e.g. `SMO S40`, `VVM S320` |
| Firmware version | e.g. `4.12.6` (Menu 3.7 on the controller) |
| Home Assistant version | e.g. `2025.7.0` |
| Installation method | Local add-on / GitHub add-on store |
| Bridge log level | `info` / `debug` |
| Active mode | `essential` / `monitoring` / `advanced` / `menus` / `all` / `none` |

## Accessories connected

List any accessories connected to the controller's internal bus (e.g. THS-10 room sensor, ERS S10, AXC 30, S135, pool heating). Write "none" if no accessories.

## If an accessory or a point is involved

Answer what you can. [Troubleshooting](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/blob/main/DOCS.md#troubleshooting) ("An accessory or a point behaves unexpectedly") says how to find each one. Delete this section if it does not apply.

- What the controller's own display shows:
- Does it also happen with the app stopped? yes / no / not tried
- Is the API user read-only (Menu 7.5.15)? yes / no
- Point ids and their values in the bridge:
- Point list (`points.json`) attached, with private details removed? yes / no

## Steps to reproduce

1. 
2. 
3. 

## What actually happens

Describe what the bridge does instead of what you expected.

## Relevant log output

Paste the relevant section from the add-on log. Set log level to `debug` first if the `info` log does not show the problem.

```
paste log lines here
```

## Additional context

Any other information that might be relevant — automations involved, recent HA or firmware updates, unusual network setup.
