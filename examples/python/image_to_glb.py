"""Image in, GLB out: send a picture, wait for the task, download the model.

    DECENMIND_API_KEY=dmk_... python image_to_glb.py chair.png chair.glb
"""
import sys

from decenmind import Client

image, out = sys.argv[1], sys.argv[2]
client = Client()  # reads DECENMIND_API_KEY

task_id = client.image_to_model(image)  # uploads the file and starts the task
task = client.wait(task_id, on_update=lambda t: print(t.status, t.progress))
with open(out, "wb") as f:
    f.write(client.model(task))
print("saved", out)
