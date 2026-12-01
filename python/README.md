# decenmind (Python)

The client of the DecenMind 3D task API: an image in, a checked GLB model out. Sync and async, typed, no dependencies,
Python 3.10 or newer.

## Quick start

1. Install, from the wheel or from this folder:

   ```
   python -m venv venv
   venv/bin/pip install .            (Windows: venv\Scripts\pip install .)
   ```

2. Give it your API key (from https://decenmind.ai/). Windows PowerShell: `$env:DECENMIND_API_KEY = "dmk_..."`, elsewhere
   `export DECENMIND_API_KEY=dmk_...`. A key the DecenMind command line keeps (`decenmind key set`) is used without it.

3. Once for a key, `terms.py`: it shows where the terms are; read them, then run it again with the version
   (`python terms.py <version>`) to accept them.

   ```python
   import sys
   from decenmind import Client

   c = Client()
   print(c.accept_terms(sys.argv[1]) if len(sys.argv) > 1 else c.terms())
   ```

4. `make.py`, beside a picture `chair.png` (PNG or JPEG, at most 8 MB and 4096 pixels a side, one thing on a plain background):

   ```python
   from decenmind import Client

   task = Client().make("chair.png", "chair.glb", on_update=lambda t: print(t.status, t.progress))
   print("done:", task.credits_consumed, "credits")
   ```

5. `venv/bin/python make.py` (Windows: `venv\Scripts\python make.py`). `chair.glb` opens in Blender or any glTF viewer.

No key yet, or just trying? A played API (it makes a triangle, not your chair) runs on your own computer with
`python tests/played.py` (in the source package); it prints the two variables to set.

## Calls

`Client` and `AsyncClient` have the same calls; `AsyncClient`'s are awaited. Every call takes `timeout` (seconds) and ends
by it.

| Call | Gives |
|---|---|
| `estimate(image)`, `estimate(task_id=...)` | what a task would cost; nothing is made, no picture is sent |
| `make(image, path)` | image (or `{"front": ..., "back": ...}`) to a GLB file: create, wait, download |
| `image_to_model(image)`, `multiview_to_model(views)`, `texture_model(task_id)` | the new task's id |
| `create(path, body, idempotency_key=...)` | any task of the API; the same key and body are the same task for a day |
| `task(id)`, `tasks(ids)` | tasks as they are now |
| `wait(id, on_update=...)` | the succeeded task, or its failure raised |
| `model(task)`, `download(task, path)` | the GLB, whole or an error |
| `cancel(id)` | the task after |
| `upload(image)`, `presign()`, `upload_to(link, image)` | a `file_token` |
| `terms()`, `accept_terms(version)` | the terms, and their acceptance by a person who has read them |
| `balance()`, `usage()`, `usage_history(start_time=..., cursor=...)` | credits; the last 100 charges; a window's, by pages |
| `verify_webhook(body, signature, secret)` | a webhook's event, if it is really the API's |

An image is a path, bytes, an open binary file, a `file_token`, or an `https://` URL.

```python
import asyncio
from decenmind import AsyncClient

async def main():
    c = AsyncClient()
    ids = [await c.image_to_model(p) for p in ("a.png", "b.png")]
    for t in await asyncio.gather(*(c.wait(i) for i in ids)):
        await c.download(t, f"{t.id}.glb")

asyncio.run(main())
```

## Errors

Every failure is a `DecenMindError` with `code`, `message`, `status`, `retryable`, `task_id`, `request_id`, `suggestion`.

| Code | What happened |
|---|---|
| `E_INVALID` | caught before anything was sent |
| `E_API<n>` | the API refused: 2 the key, 1004 a parameter, 1007 too many requests, 2000 too many tasks at once, 2005 the key may not make tasks, 2006 the terms are not accepted, 2010 not enough credits, 4090 an idempotency key used before, 4510 not offered in this country |
| `E_TASK<n>` | the task failed: 3001 its time passed, 3002 it failed on every attempt, 3004 the model was not usable, ... |
| `E_CANCELLED`, `E_NOMODEL`, `E_BADOUTPUT` | cancelled; no model to give; the file is not a whole GLB |
| `E_DEADLINE`, `E_NETWORK` | the call's time passed; no answer. The task, if one was created (`task_id`), goes on |
| `E_PROTOCOL`, `E_HTTP<status>` | an answer that is not the API's |

Reads, uploads and cancels are tried again (no answer, 429, 5xx; `Retry-After` counts) inside their time. So
is a create: each has an `Idempotency-Key`, and one whose answer was lost is still one task. A file that exists is kept unless
`overwrite=True`.

The key is sent to the API's own address only: not with downloads, not to a redirect, never over plain http except to this
computer. `HTTPS_PROXY` / `NO_PROXY` are used.

## Into a game project

```
python -m decenmind.engine path/to/project oak_chair chair.png --dry-run     # check, and what it would cost
python -m decenmind.engine path/to/project oak_chair chair.png
```

The model goes to `decenmind/oak_chair.glb` of a Godot project, or `Assets/DecenMind/oak_chair.glb` of a Unity project that
has a GLB importer (`com.unity.cloud.gltfast`); the engine imports it when its window has the focus next. Beside it,
`oak_chair.decenmind.json` says which task made it and under which licence. No engine is started (and it was
not tried in their editors yet), and a folder the engine
would not import from is refused before anything costs. `--overwrite` replaces the model and keeps the engine's own file beside
it, so scenes that use it go on to. In a program: `decenmind.engine.make(client, project, name, image)`.
