# setChargeRule API Command

## Introduction

The setChargeRule API command adds a charge rule, or replaces the rule with
the `id` it gives. It changes only that rule, so two pages or automations
editing different rules never undo each other. A one-off "charged by" from a
home automation system is a rule with a `date`.

## Format of request

The request body is a rule as JSON:

| Field | Description |
| --- | --- |
| **id** | Leave out to add a rule. Give the `id` from [getChargeRules](getChargeRules.md) to replace that rule. |
| **timing** | `start` charges from `from` until `to`. `late` finishes by `to`, starting each car as late as it can. |
| **from** | Minutes after midnight. For `start`, required: when charging starts. For `late`, optional: no car starts before it. |
| **to** | Minutes after midnight, required. For `start`, when charging stops; for `late`, when cars must be charged by. Less than `from` runs overnight. |
| **days** | Weekly: a bitmap of days, Monday 1, Tuesday 2, Wednesday 4 … Sunday 64. |
| **date** | Once, instead of `days`: a date such as `2026-12-25`, the day of `to` for `late` and of `from` for `start`. |
| **car** | The VIN of one car TWCManager knows. Leave out for every car. |
| **limit** | Charge limit from 50 to 100. Leave out to keep each car's own. |
| **amps** | The most current that cars under the rule share, up to `wiringMaxAmpsAllTWCs`. Leave out for all the install allows. |
| **active** | `false` keeps the rule but switches it off. Default `true`. |
| **overrun** | For `late`: `true` keeps charging a car still short at `to` until it reaches its target or the charge limit it reports. Default `true` for a `date` rule, `false` for a weekly one. |

`legacy` and `created` in the body are ignored: TWCManager sets them.

The response is the rule as stored, with its `id`, status 200. A rule that
cannot be saved gets status 400 and `{"error": "<what is wrong>"}`, and
nothing changes. That includes an unknown `id` or `car`, `amps` above the
wiring limit, a `date` whose time has passed, and `cheap` timing, which needs
a price forecast. A rule still charging a car past its deadline can be
switched off or changed while its `date`, `from` and `to` stay as they are.

To have a car full by 11:00 on 25 December:

```
curl -X POST -d '{
	"timing": "late",
	"to": 660,
	"date": "2026-12-25",
	"car": "5YJ3E1EA1KF000001",
	"limit": 100
}' http://192.168.1.1:8080/api/setChargeRule
```

## Format of response

```json
{
    "id": "8c41d07a",
    "timing": "late",
    "from": null,
    "to": 660,
    "date": "2026-12-25",
    "car": "5YJ3E1EA1KF000001",
    "limit": 100,
    "amps": null,
    "active": true,
    "overrun": true,
    "created": "2026-12-20T18:02:11",
    "legacy": false
}
```
