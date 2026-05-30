# State Delta Protocol

## Format

```json
{"task_id":"...", "from_phase":"...", "to_phase":"...", "delta":{"key":"value"}}
```

## Rules

- Only transmit changed fields
- Reference immutable context by ID, not value
- STATE.json is append-only delta log
- Full state reconstructable by replaying deltas

## Example

```json
{"task_id":"c0142","from_phase":"init","to_phase":"build","delta":{"step_current":"compile"}}
```
