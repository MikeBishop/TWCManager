# deleteChargeRule API Command

## Introduction

The deleteChargeRule API command removes the charge rule with the `id` it
gives. A car charging under the rule returns to the active policy and its own
charge limit. To keep a rule but stop it, set `active` to `false` with
[setChargeRule](setChargeRule.md) instead.

## Format of request

```
curl -X POST -d '{"id": "8c41d07a"}' http://192.168.1.1:8080/api/deleteChargeRule
```

## Format of response

Status 204 and no body when the rule is removed. Status 404 and
`{"error": "..."}` when no rule has that `id`, and 400 when the body has no
`id`.
