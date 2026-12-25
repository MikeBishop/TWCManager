# Charge Scheduling

The Schedule page holds a list of charge rules. Keep as many as you need, each
repeating weekly or happening once, for one car or all of them.

## Reading a rule

Each line reads as a sentence:

> Charge **all cars** to **80%** **finishing at** **07:00** **weekly** on **M T W T F**

- **On/off box**: clear it to switch the rule off without deleting it. **×**
  deletes the rule at once.
- **Car**: all cars, or one car.
- **Limit**: the charge limit, or "its own limit" to leave the car's as it is.
- **starting at ... until**: charging starts at the first time and ends at the
  second. An "until" earlier than the start runs overnight.
- **finishing at**: each car starts as late as it can and still reach the limit
  by this time, so its battery sits full for as short a time as possible.
- **weekly** or **once**: tick days, or pick a date. The day or date is the one
  the rule starts on for "starting at", and finishes on for "finishing at". A
  rule from 22:00 until 06:00 ticked on Monday runs into Tuesday morning. A
  once rule is removed after its time has passed.
- **more**:
  - **no earlier than** ("finishing at" only): no car starts before this time.
    Without it, a weekly rule can start a car up to 48 hours ahead if it needs
    that long, and a once rule any time after you add it.
  - **if not done by then** ("finishing at" only): **keep charging** until the
    car reaches its limit or is unplugged, or **stop**. A car with no battery
    reading stops at the finish time either way. Once rules default to keep
    charging, weekly rules to stop.
  - **at most ... A**: the most current the cars under this rule share. Left
    empty, they can use all your wiring allows.

The time picker steps by 15 minutes. Changes are saved as you make them.

The text at the end of a line says what the rule is doing, for example "starts
about Tue 03:10", "charging at 24 A", "done", "off" or "blocked by" a policy.
"no charging point" means TWCManager does not yet know which EVSE the car is
on.

## Green energy, and otherwise

The page lists what decides charging in the order it applies:

1. Charge Now and emergency policies, while they apply. They pause rules.
2. Charge rules.
3. **Then, green energy**: charge from your green energy surplus.
   - **sunrise to sunset** (6am to 8pm until TWCManager has looked up sunrise
     and sunset for your home location), for solar;
   - **07:00 to sunset**, or another hour, to ignore it before then, for
     example where morning sun is weak;
   - **at any hour**, for green energy that is not only solar, such as a
     battery: charging follows your generation and consumption day and night,
     and **Otherwise** does not apply;
   - **not used**.

   **to** sets the limit cars charge to from green energy.
4. **Otherwise**, when nothing above applies: **don't charge**, or **charge
   at** a set rate **to** a limit.

A limit of **its own limit** leaves the car's limit as it is.

## Frequently asked questions

### How do I have the car full for a trip next Friday?

Add a rule: choose the car, set the limit to 100%, choose **finishing at** and
your departure time, choose **once** and pick Friday's date. Your other rules
stay as they are.

### How do I charge only overnight?

Add a rule for all cars, **starting at** the time your night rate begins,
**until** the time it ends, on every day. Set **Otherwise** to **don't
charge**. With solar, **green energy** still charges from surplus in daylight;
set it to **not used** to charge only overnight.

### How do I stop charging when the cheap rate ends?

With a "starting at" rule, set "until" to the time the rate ends. With a
"finishing at" rule, finish by that time and set **more** > **if not done by
then** to **stop**. A car that is not full then charges from green energy, if
it is used at that hour, and otherwise follows **Otherwise**.

### What happens when two rules cover the same car?

Both apply. Rules have no order, and none overrides another. Once both have
started, the car charges to the higher limit, at the higher rate. For example,
with a weekly rule to 70% and a once rule to 100%, the car goes to 100% only
once the second has started.

Two cases differ:

- A car started by a "finishing at" rule, or by a "starting at" rule that names
  it, keeps to that rule's limit until it reaches it, even while a "starting
  at" rule for all cars has a higher one.
- When two "starting at" rules for all cars are open at once, the one that ends
  last sets the rate and limit.

### How do I pause a rule?

Clear the box at the start of its line. A car charging under it is released.

### Does Charge Now still work?

Yes. Charge Now and emergency policies, such as one that avoids peak hours,
pause rules while they apply. A car that had started picks up again afterwards.
See [Policy Customization](PolicyCustomization.md#planned-charges).

### What happened to the schedule I had before upgrading?

It becomes one rule the first time the new release starts, with the charge
limit Scheduled Charging had at that moment. Flex start becomes "finishing at".
Changing `scheduledLimit` in `config.json`, or the Scheduled Charging policy's
`charge_limit`, no longer changes that rule: set its limit on the Schedule
page. The exception is a custom policy list that gives Scheduled Charging its
own `charge_limit`: that limit applies while a "starting at" rule for all cars
is charging. "Finishing at" rules and rules for one car use their own limit.

If you go back to an earlier release, it finds your schedule as it was when you
upgraded. Changes made to rules since then are not carried back. The
green energy and **Otherwise** choices are settings the earlier release reads, so
changes to those stay.

### Can my home automation add a rule?

Yes, with the
[setChargeRule](modules/control_HTTP_API/setChargeRule.md) API command.
[setScheduledChargingSettings](modules/control_HTTP_API/setScheduledChargingSettings.md)
still works, and edits one rule.

## How cars are started

A "starting at" rule for all cars charges every plugged-in car from the start
time until the end. Other rules work car by car:

- They work for every car TWCManager can identify, on any EVSE it manages.
- Cars sharing a circuit are planned together, so each starts early enough to
  finish while sharing it.
- Until a car's start, it charges as it would without the rule.
- Once started, a car keeps charging until it reaches its limit or the rule's
  time ends, unless the rule is set to keep charging. Under a "finishing at"
  rule, a car that turns out not to need charging for another hour or more
  (its battery is smaller than assumed, say) stops, and starts again then.
- When a car can't reach its limit in time even charging flat out from the
  start of its window, the rule's status says it may not. Under a grid limit
  this is a forecast from the house's usual load.

For "finishing at" rules:

- A car with no battery reading is assumed to be empty, so it starts early
  rather than finishing late.
- A car whose own charger is slower than its EVSE is planned at its own rate,
  once the Tesla API or BLE has read it charging on an EVSE that offered more
  than it could take. TWCManager remembers that rate across restarts.
- A car slows its own charging above 92%, sooner on a faster circuit, and its
  last point takes up to an hour, so a limit above 92% gets extra time. Once a
  car is charging toward its limit, the plan uses the car's own time to full
  instead (on Fleet Telemetry, when the config includes `TimeToFullCharge`).
- If you set a grid limit (`maxAmpsAllowedFromGrid`), the start is planned
  against the house's own draw at the same time on each of the last two days,
  so a brief spike in the house's load doesn't start a car early. This needs an EMS module reporting consumption, and a day of
  history to take effect; changing the limit takes effect at once.

### Pack size

A car on Fleet Telemetry whose telemetry config includes
`NominalFullPackEnergyKwh` is planned with the pack size it reports. Otherwise,
TWCManager learns each car's pack size once the car has charged about 10% of
its battery in one session, for cars it reads through the Tesla API, BLE or
TeslaMate. Until then, and for other cars read only through Fleet Telemetry, the
start time is worked out from a pack size of 100 kWh unless you set one. A
100 kWh pack is the largest TWCManager expects, so a smaller car starts earlier
than it needs to and finishes ahead of time. To start a new car closer to the
deadline before its pack is learned, set its usable pack size with the
`flexBatterySize` parameter of the
[setScheduledChargingSettings](modules/control_HTTP_API/setScheduledChargingSettings.md)
API command.
