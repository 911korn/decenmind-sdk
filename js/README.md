# decenmind

Client, command line and MCP server of the DecenMind 3D task API: 3D models (GLB) from images. Node.js 20 or newer.

The service is provided by DecenMind. You need an API key (`dmk_...`) from it. The quick start: `decenmind docs`

## Command line

```
decenmind key set                       # paste the key; kept readable by you only
decenmind terms                         # read them, then: decenmind terms accept <version>
decenmind doctor                        # the key, the API, this machine
decenmind make chair.png --dry-run      # what it would cost
decenmind make chair.png --out chair.glb
decenmind make front.png --left left.png --back back.png --out chair.glb
decenmind texture <task> --out painted.glb
decenmind batch chairs.json --dir out   # many; run it again to go on
decenmind help
```

Every command prints JSON and ends by its deadline (`--deadline` seconds). Exit codes: 0 done, 2 usage, 3 the task failed,
4 a deadline passed (the task goes on: `decenmind wait <task>`), 1 anything else. A file that exists is kept unless
`--overwrite`.

## TypeScript / JavaScript

```ts
import { readFileSync, writeFileSync } from "node:fs";
import { TaskClient } from "decenmind";

const api = new TaskClient({ key: process.env.DECENMIND_API_KEY! });
const id = await api.createFromViews({ front: new Uint8Array(readFileSync("chair.png")) });
const task = await api.wait(id, { deadlineMs: 3 * 3600_000, onUpdate: (t) => console.log(t.status, t.progress) });
writeFileSync("chair.glb", await api.model(task));
```

| Call | Returns |
|---|---|
| `upload(bytes)` | a file_token |
| `imageToModel(input, options)`, `multiviewToModel(views, options)`, `textureModel(task, options)`, `createFromViews(views, options)` | a task_id |
| `estimate(path, body)` | what a create would cost; nothing is made |
| `get(id)`, `list(ids)`, `wait(id, { deadlineMs })`, `cancel(id)` | tasks |
| `model(task, { which? })` | the bytes of a whole GLB |
| `terms()`, `acceptTerms(version)` | the terms; accepted once, by a person, before the first upload or task |
| `balance()`, `usage()`, `usageHistory({ start_time, end_time, page_size, cursor })` | credits |

Every call ends by its deadline, with its result or a `DecenMindError` (`code`, `status`, `retryable`, `job`): a failed task
is `E_TASK<error_code>`, a cancelled one `E_CANCELLED`, a refused request `E_API<code>`. Every create has an `Idempotency-Key`:
one whose answer was lost is sent again and is still one task.

## MCP

`decenmind mcp` serves the Model Context Protocol on standard input and output (2026-07-28, and the earlier revisions that
open with `initialize`).

```json
{ "mcpServers": { "decenmind": { "command": "decenmind", "args": ["mcp"], "env": { "DECENMIND_API_KEY": "dmk_..." } } } }
```

Without `env` it uses the key of `decenmind key set`. Tools: `estimate_cost`, `image_to_model`, `multiview_to_model`,
`texture_model`, `upload_file`, `get_task`, `list_tasks`, `wait_task`, `cancel_task`, `download_model`, `balance`,
`usage_history`. It reads only PNG and JPEG files and writes only `.glb` files, never over one that exists unless told to.

## Working on it

```
npm install
npm run typecheck && npm run build && npm test
npm pack
```

Apache-2.0 licence.
