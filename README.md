# DecenMind SDK

DecenMind turns a picture into a 3D model: send an image in, get a checked GLB model out.
This repository holds the open SDK: a Python client, a JavaScript client with a command line, and an MCP server.

Install:

```
pip install ./python        # Python 3.10+, no dependencies
cd js && npm install        # Node.js 20+ (command line: npx decenmind help)
```

Get an API key at https://decenmind.ai/ and set `DECENMIND_API_KEY`.

## Python

```python
from decenmind import Client

client = Client()  # reads DECENMIND_API_KEY
task = client.make("chair.png", "chair.glb", on_update=lambda t: print(t.status, t.progress))
print("done, credits used:", task.credits_consumed)
```

## JavaScript

```ts
import { readFileSync, writeFileSync } from "node:fs";
import { TaskClient } from "decenmind";

const api = new TaskClient({ key: process.env.DECENMIND_API_KEY! });
const id = await api.createFromViews({ front: new Uint8Array(readFileSync("chair.png")) });
const task = await api.wait(id, { deadlineMs: 3600_000, onUpdate: (t) => console.log(t.status, t.progress) });
writeFileSync("chair.glb", await api.model(task));
```

Command line: `decenmind make chair.png --out chair.glb`. More: [python/README.md](python/README.md), [js/README.md](js/README.md),
[examples/](examples/).

## Links

- Documentation: https://decenmind.ai/docs/
- Website: https://decenmind.ai/

Licensed under Apache-2.0. Security: see [SECURITY.md](SECURITY.md).
