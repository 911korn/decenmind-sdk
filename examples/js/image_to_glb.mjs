// Image in, GLB out: send a picture, wait for the task, download the model.
//   DECENMIND_API_KEY=dmk_... node image_to_glb.mjs chair.png chair.glb
// Run `npm install && npm run build` in ../../js first.
import { readFileSync, writeFileSync } from "node:fs";
import { TaskClient } from "../../js/dist/index.js";

const [image, out] = process.argv.slice(2);
const api = new TaskClient({ key: process.env.DECENMIND_API_KEY });

const id = await api.createFromViews({ front: new Uint8Array(readFileSync(image)) });
const task = await api.wait(id, { deadlineMs: 3600_000, onUpdate: (t) => console.log(t.status, t.progress) });
writeFileSync(out, await api.model(task));
console.log("saved", out);
