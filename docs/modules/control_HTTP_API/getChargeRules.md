# getChargeRules API Command

## Introduction

The getChargeRules API command returns every charge rule, with when it next
applies and what each car under it is doing now. Rules are not ordered: no
rule takes priority over another. Change the list with
[setChargeRule](setChargeRule.md) and [deleteChargeRule](deleteChargeRule.md).

## Format of request

An example of how to call this function via cURL is:

```
curl -X GET http://192.168.1.1:8080/api/getChargeRules
```

## Format of response

```json
{
    "rules": [
        {
            "id": "3f9a1c2e",
            "timing": "late",
            "from": 1350,
            "to": 375,
            "days": 2,
            "car": null,
            "limit": 80,
            "amps": 16.0,
            "active": true,
            "overrun": false,
            "created": "2026-12-19T09:12:00",
            "legacy": true,
            "next": "2026-12-21T22:30:00",
            "status": [
                {
                    "rule": "3f9a1c2e",
                    "vin": "5YJ3E1EA1KF000001",
                    "target": 80,
                    "packKWh": 75,
                    "deadline": "2026-12-22T06:15:00",
                    "plannedStart": "2026-12-22T01:40:00",
                    "started": false,
                    "blockedBy": null,
                    "amps": null,
                    "reached": false,
                    "late": false,
                    "mayMiss": false
                }
            ]
        }
    ]
}
```

Each rule has the fields that [setChargeRule](setChargeRule.md) takes, and:

| Field | Description |
| --- | --- |
| **legacy** | `true` for the rule that [setScheduledChargingSettings](setScheduledChargingSettings.md) edits. |
| **created** | When the rule was first saved, local time. |
| **next** | When the rule's current or next window opens, local time, or `null` if it has none: switched off, or a date that has passed. |
| **status** | One entry for each plugged-in car under the rule while its window is open, and one for a rule whose `car` TWCManager does not know. A `start` rule for every car has none: it runs as the Scheduled Charging policy. |

Each status entry has:

| Field | Description |
| --- | --- |
| **rule** | The `id` of the rule. |
| **vin** | The car. |
| **target** | The charge limit it charges to: the rule's `limit`, else the car's own. |
| **packKWh** | The usable pack size it is planned with. |
| **deadline** | When the window ends, local time. |
| **plannedStart** | When it started, or is planned to start, local time. |
| **started** | `true` once it has started under this rule. |
| **blockedBy** | Why it is not charging under the rule: the name of a policy that takes priority, `no charging point`, `unknown car`, or `null`. |
| **amps** | The rate it is held at while started, else `null`. |
| **reached** | `true` when it is at its target. |
| **late** | `true` when it is still charging past the deadline (`overrun`). |
| **mayMiss** | `true` when, even at its full rate from now or from when the window opens, it may not reach its target by the deadline. |
